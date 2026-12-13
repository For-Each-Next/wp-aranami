"""Collect Chinese Video games assessment spans from exact talk history.

Each maintenance pass revisits a bounded rotating cohort. It resumes
pinned scans and extends finished coverage only through verified parent
links or repeated observations of the same talk head.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, islice
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.articles import assessment_history as store
from data.articles.assessment_history import (
    AssessmentHistory,
    AssessmentSpan,
    AssessmentStatus,
    ScanCheckpoint,
)
from data.collection_leases import collection_lease
from data.revisions import RevisionStore
from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES
from shared.sources.assessment_history import (
    HistoricalRevision,
    HistoryBudget,
    read_talk_revision_batches,
)
from shared.sources.quarry.revisions import revision_metadata
from shared.sources.wiki import template_aliases
from tasks.zhwiki.assessment_banner import CONTRACT, banner_class

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

type ClassParser = Callable[[str | None], str | None]
type _Member = tuple[int, int, int, str | None]
type _BackfillOutcome = tuple[_Member, bool]

_LOG = logging.getLogger(__name__)
_PASS_SECONDS = 45
_TALKS_PER_BATCH = 50
_CONTENT_BATCHES_PER_GROUP = 4


def _same_state(first: AssessmentSpan, second: AssessmentSpan) -> bool:
    """Compare states independently of their timestamps.

    Returns:
        Whether both spans have the same status and raw grade.
    """
    return (first.status, first.raw_class) == (second.status, second.raw_class)


def _state(
    revision: HistoricalRevision,
    parse: ClassParser,
    *,
    gap: bool,
) -> tuple[AssessmentStatus, str | None]:
    """Distinguish an absent banner from unknown and listed states.

    Returns:
        Status and a raw assessment only when the parser resolves one.
    """
    if gap:
        return "gap", None
    if revision.text is None:
        return "hidden", None
    raw_class = parse(revision.text)
    if raw_class is None:
        return "unparseable", None
    if raw_class == "not-listed":
        return "not-listed", None
    return "listed", raw_class


@dataclass(slots=True)
class _Scan:
    """Accumulate compressed evidence in exact newest-first order."""

    page_id: int
    talk_page_id: int
    checked_head: int
    observed_at: dt.datetime
    next_revision: int
    prior: AssessmentHistory | None = None
    head_timestamp: dt.datetime | None = None
    reverse_spans: list[AssessmentSpan] = field(default_factory=list)
    changed: bool = False
    stalled: bool = False
    unparseable: bool = False
    visibility_version: str | None = None

    @property
    def anchor_revision(self) -> int:
        """The exact prior head, or zero for a full scan."""
        return self.prior.checked_head if self.prior is not None else 0

    @property
    def active(self) -> bool:
        """Whether the scan can consume more exact revisions."""
        return not self.stalled and self.next_revision > self.anchor_revision

    def consume(
        self,
        revision: HistoricalRevision,
        parse: ClassParser,
    ) -> None:
        """Follow a parent and compress adjacent equal states.

        Broken links carry explicit unknown coverage. Same-second edits
        retain the newest state for that second.
        """
        if revision.revision_id > self.next_revision:
            # Unlinked rows can share the selected page ID.
            return
        span = self.reverse_spans[-1] if self.reverse_spans else None
        end = span.started_at if span is not None else self.observed_at
        gap = revision.revision_id != self.next_revision
        utc_timestamp = revision.timestamp.utcoffset() == dt.timedelta(0)
        if (
            not 0 <= revision.parent_id < revision.revision_id
            or not utc_timestamp
            or revision.timestamp > end
            or (span is None and gap)
        ):
            self.stalled = True
            # An exact head newer than this observation can be retried.
            self.unparseable = (
                span is not None
                or gap
                or not utc_timestamp
                or revision.timestamp <= end
            )
            return
        status, raw_class = _state(revision, parse, gap=gap)
        if span is None or revision.timestamp < end:
            earlier = AssessmentSpan(
                revision.timestamp,
                end,
                raw_class,
                status,
            )
            if span is not None and _same_state(span, earlier):
                self.reverse_spans[-1] = replace(
                    span,
                    started_at=earlier.started_at,
                )
            else:
                self.reverse_spans.append(earlier)
        if self.head_timestamp is None:
            self.head_timestamp = revision.timestamp
        self.next_revision = revision.parent_id
        self.changed = True
        if self.prior is not None and (
            self.next_revision < self.anchor_revision
            or (
                self.next_revision == self.anchor_revision
                and revision.timestamp < self.prior.head_timestamp
            )
        ):
            # This prefix cannot connect to the retained head. Resume
            # without that bound on the next request.
            self.prior = None

    def exhaust(self) -> None:
        """Close a readable prefix or release its saved anchor."""
        if self.prior is None:
            self.next_revision = 0
        else:
            self.prior = None
        self.changed = True

    def checkpoint(
        self,
        runtime: Path,
        parser_contract: str,
    ) -> AssessmentHistory | None:
        """Save exact progress or atomically publish completion.

        Returns:
            The committed history when the scan finished.
        """
        if not self.changed or self.head_timestamp is None:
            return None
        spans = tuple(reversed(self.reverse_spans))
        history = AssessmentHistory(
            self.page_id,
            self.talk_page_id,
            self.checked_head,
            self.head_timestamp,
            self.observed_at,
            parser_contract,
            spans,
            visibility_version=self.visibility_version,
            parsed_at=dt.datetime.now(dt.UTC),
        )
        if self.next_revision > self.anchor_revision:
            store.save_checkpoint(
                runtime,
                ScanCheckpoint(
                    history,
                    self.next_revision,
                    self.anchor_revision,
                ),
            )
            return None
        if self.prior is not None:
            history = replace(
                history,
                spans=_appended(self.prior.spans, spans),
            )
        store.commit(runtime, history)
        return history


def _appended(
    older: tuple[AssessmentSpan, ...],
    newer: tuple[AssessmentSpan, ...],
) -> tuple[AssessmentSpan, ...]:
    """Join verified exact-parent ranges at the oldest new revision.

    Returns:
        Combined spans, merging equal grades across the exact boundary.
    """
    first = newer[0]
    prefix = [span for span in older if span.started_at < first.started_at]
    if not prefix:
        return newer
    if _same_state(prefix[-1], first):
        first = replace(first, started_at=prefix.pop().started_at)
    else:
        prefix[-1] = replace(prefix[-1], ended_at=first.started_at)
    return (*prefix, first, *newer[1:])


def _matches(
    history: AssessmentHistory,
    talk_page_id: int,
    parser_contract: str,
    visibility_version: str | None,
) -> bool:
    """Compare saved states to the selected talk and parser.

    Returns:
        Whether both provenance keys agree.
    """
    return (
        history.talk_page_id == talk_page_id
        and history.parser_contract == parser_contract
        and visibility_version in {None, history.visibility_version}
    )


def _reobserve(
    history: AssessmentHistory,
    observed_at: dt.datetime,
) -> AssessmentHistory:
    """Extend the observation of an unchanged talk head.

    Returns:
        The same parsed states with a checked new end.
    """
    return replace(
        history,
        observed_at=observed_at,
        spans=(
            *history.spans[:-1],
            replace(history.spans[-1], ended_at=observed_at),
        ),
    )


def _select_scan(
    runtime: Path,
    member: _Member,
    observed_at: dt.datetime,
    parser_contract: str,
) -> _Scan | AssessmentHistory | None:
    """Reuse complete coverage or choose the next exact source range.

    Returns:
        The exact saved history, an admitted scan, or none if stale.
    """
    page_id, talk_page_id, checked_head, visibility_version = member
    saved = store.load(runtime, page_id)
    prior = (
        saved
        if saved is not None
        and _matches(saved, talk_page_id, parser_contract, visibility_version)
        else None
    )
    if prior is not None and prior.checked_head == checked_head:
        if observed_at > prior.observed_at:
            prior = _reobserve(prior, observed_at)
            store.commit(runtime, prior)
        return prior
    if saved is not None and saved.observed_at > observed_at:
        return None
    if prior is not None and prior.checked_head > checked_head:
        prior = None
    checkpoint = store.load_checkpoint(runtime, page_id)
    if checkpoint is not None:
        history = checkpoint.history
        earliest_observation = (
            saved.observed_at if saved else history.observed_at
        )
        prior_head = prior.checked_head if prior else 0
        if (
            _matches(
                history,
                talk_page_id,
                parser_contract,
                visibility_version,
            )
            and history.checked_head <= checked_head
            and earliest_observation <= history.observed_at <= observed_at
            and checkpoint.anchor_revision in {0, prior_head}
        ):
            if history.checked_head == checked_head:
                history = _reobserve(history, observed_at)
            return _Scan(
                page_id,
                talk_page_id,
                history.checked_head,
                history.observed_at,
                checkpoint.next_revision,
                prior if checkpoint.anchor_revision else None,
                history.head_timestamp,
                list(reversed(history.spans)),
                visibility_version=history.visibility_version,
            )
    return _Scan(
        page_id,
        talk_page_id,
        checked_head,
        observed_at,
        checked_head,
        prior,
        visibility_version=visibility_version,
    )


def _check_anchors(
    site: BaseSite,
    scans: dict[int, _Scan],
    budget: HistoryBudget,
) -> None:
    """Release a saved bound when a pending exact parent disappeared.

    A later pass can then inspect visible revisions below the old head.
    Identical existing parents remain eligible for exact-tail reuse.
    """
    pending = {
        scan.next_revision: scan
        for scan in scans.values()
        if scan.active
        and scan.prior is not None
        and scan.reverse_spans
        and not scan.changed
    }
    if not pending or not budget.admit():
        return
    metadata = revision_metadata(site, pending)
    for identifier, scan in pending.items():
        if metadata.get(identifier, {}).get("page_id") != scan.talk_page_id:
            scan.prior = None
            scan.changed = True


def _checkpoint_scans(
    runtime: Path,
    scans: dict[int, _Scan],
    parser_contract: str,
    missing: set[int] | None,
) -> dict[_Member, bool]:
    """Retain independent progress and close exhausted readable spans.

    Returns:
        Completed backfill keys with known chart coverage.
    """
    completed = {}
    for scan in scans.values():
        exhausted = missing is not None and (
            scan.talk_page_id in missing or scan.unparseable
        )
        if exhausted and scan.reverse_spans:
            scan.exhaust()
        try:
            history = scan.checkpoint(runtime, parser_contract)
        except OSError, ValueError:
            _LOG.warning(
                "Cannot save article %s assessment metadata.",
                scan.page_id,
                exc_info=True,
            )
            continue
        if missing is None:
            continue
        key = (
            scan.page_id,
            scan.talk_page_id,
            scan.checked_head,
            scan.visibility_version,
        )
        if history is not None:
            completed[key] = any(
                span.status == "listed" for span in history.spans
            )
        elif exhausted and not scan.reverse_spans:
            completed[key] = False
    return completed


def _collect_group(  # ruff: ignore[too-many-arguments] - Explicit source/parse admission and checkpoint scope.
    site: BaseSite,
    members: pl.DataFrame,
    *,
    runtime: Path,
    observed_at: dt.datetime,
    parser_contract: str,
    parse: ClassParser,
    budget: HistoryBudget,
    backfill: list[_BackfillOutcome] | None = None,
) -> bool:
    """Process mixed batches and checkpoint through source failures.

    Returns:
        Whether the group has resolved work or received a content batch.
    """
    scans = {}
    completed = {}
    for member in members.iter_rows():
        try:
            selected = _select_scan(
                runtime,
                member,
                observed_at,
                parser_contract,
            )
        except OSError, ValueError:
            _LOG.warning(
                "Cannot read article %s assessment metadata.",
                member[0],
                exc_info=True,
            )
            continue
        if isinstance(selected, _Scan):
            scans[selected.talk_page_id] = selected
        elif backfill is not None and selected is not None:
            completed[member] = any(
                span.status == "listed" for span in selected.spans
            )
    missing = set() if backfill is not None else None
    received_batch = False
    try:
        batches = (
            read_talk_revision_batches(
                site,
                {talk: scan.next_revision for talk, scan in scans.items()},
                budget=budget,
                stops={
                    talk: scan.anchor_revision or None
                    for talk, scan in scans.items()
                },
                active=lambda talk: scans[talk].active,
                missing=missing,
            )
            if scans
            else ()
        )
        for batch in islice(batches, _CONTENT_BATCHES_PER_GROUP):
            received_batch = True
            for talk, revision in batch:
                if scans[talk].active:
                    scans[talk].consume(revision, parse)
        if missing is None:
            _check_anchors(site, scans, budget)
    finally:
        completed.update(
            _checkpoint_scans(runtime, scans, parser_contract, missing),
        )
        if backfill is not None:
            backfill.extend(
                (member, completed[member])
                for member in members.iter_rows()
                if member in completed
            )
    return received_batch or bool(missing) or not scans


def _members(membership: pl.DataFrame) -> pl.DataFrame:
    """Keep current project articles/lists and their exact talk heads.

    Returns:
        Unambiguous current subjects ordered by page ID.

    Raises:
        ValueError: Multiple article rows share a talk page identity.
    """
    head = next(
        (
            name
            for name in ("talk_revision", "talk_page_latest")
            if name in membership.columns
        ),
        "talk_page_rev",
    )
    members = (
        membership
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & ZHWIKI_VIDEO_GAMES.expression(
                "pa_class",
                "class",
                field="is_article",
                preserve_unknown=False,
            )
            & (pl.col("talk_page_id") > 0)
            & (pl.col(head) > 0),
        )
        .select(
            "page_id",
            "talk_page_id",
            pl.col(head).alias("talk_revision_id"),
        )
        .sort("page_id")
    )
    if members["talk_page_id"].n_unique() != members.height:
        message = "Assessment history requires unique article talk IDs."
        raise ValueError(message)
    return members


def _advance_groups(
    runtime: Path,
    members: pl.DataFrame,
    collect: Callable[[pl.DataFrame], bool],
    can_continue: Callable[[], bool],
) -> None:
    """Resume after the saved page ID across membership changes."""
    position = members["page_id"].search_sorted(
        store.read_cursor(runtime),
        side="right",
    )
    groups = chain(
        members.slice(position).iter_slices(_TALKS_PER_BATCH),
        members.head(position).iter_slices(_TALKS_PER_BATCH),
    )
    for group in groups:
        if not can_continue():
            break
        if not collect(group) and not can_continue():
            # Start the next pass with the group deferred before a read.
            break
        store.write_cursor(runtime, group["page_id"][-1])


def refresh(  # ruff: ignore[too-many-arguments] - Keep the source, budget and backfill scope explicit.
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path,
    observed_at: dt.datetime,
    should_yield: Callable[[], bool] | None = None,
    backfill: bool = False,
) -> None:
    """Advance project histories and exact partial checkpoints.

    A backfill records the parser scope after both alias lookups
    succeed.
    Complete checked heads can then be reused within that scope.

    Args:
        site: Read-only Chinese Wikipedia client.
        membership: Current or committed Video games member table.
        runtime: Runtime directory for facts and resume state.
        observed_at: Actual UTC time of the membership observation.
        should_yield: Optional check for priority work or cancellation.
        backfill: Track exact checked heads for reuse in later passes.

    Raises:
        ValueError: The supplied site or observation time is invalid.
    """
    if site.dbName() != "zhwiki" or observed_at.utcoffset() != dt.timedelta(0):
        message = "Assessment history requires Chinese Wikipedia and UTC."
        raise ValueError(message)
    deadline = monotonic() + _PASS_SECONDS
    budget = HistoryBudget(deadline=deadline, should_yield=should_yield)
    with collection_lease(runtime, "article-assessment-history") as acquired:
        if not acquired or not budget.admit():
            return
        members = _members(membership)
        if members.is_empty() and not backfill:
            return
        aliases = template_aliases(site, "Template:WikiProject Video games")
        if not budget.admit():
            return
        shells = template_aliases(site, "Template:WikiProject banner shell")
        parse = partial(
            banner_class,
            site=site,
            aliases=aliases,
            shell_aliases=shells,
        )
        parser_contract = hashlib.sha256(
            json.dumps([
                CONTRACT,
                ZHWIKI_VIDEO_GAMES.identifier,
                sorted(aliases),
                sorted(shells),
            ]).encode(),
        ).hexdigest()
        versions = RevisionStore.for_wiki(
            runtime,
            "zhwiki",
        ).talk_visibility_versions()
        members = members.join(
            versions,
            on="talk_page_id",
            how="left",
            validate="m:1",
            maintain_order="left",
        )
        checked = []
        if backfill:
            alias_checked_at = dt.datetime.now(dt.UTC)
            observed_hour = observed_at.replace(
                minute=0,
                second=0,
                microsecond=0,
            )
            saved = store.load_backfill(runtime)
            current = saved.filter(
                pl.col("parser_contract") == parser_contract,
            ).join(members, on=store.BACKFILL_KEY, how="semi")
            earliest_check = current["parser_checked_at"].min()
            members = members.join(
                current.select(store.BACKFILL_KEY),
                on=store.BACKFILL_KEY,
                how="anti",
                maintain_order="left",
            )

        def collect(group: pl.DataFrame) -> bool:
            """Attempt one group while preserving prior progress.

            Returns:
                Whether completed checks, a content batch, or a source
                failure let the rotation advance at the deadline.
            """
            try:
                return _collect_group(
                    site,
                    group,
                    runtime=runtime,
                    observed_at=observed_at,
                    parser_contract=parser_contract,
                    parse=parse,
                    budget=budget,
                    backfill=checked if backfill else None,
                )
            except OSError, SQLAlchemyError, ValueError:
                _LOG.warning(
                    "Could not read assessment talk history.",
                    exc_info=True,
                )
                return True

        def can_continue() -> bool:
            """Check admission without consuming a paced request.

            Returns:
                Whether more groups can begin in this pass.
            """
            return monotonic() < deadline and not (
                should_yield and should_yield()
            )

        _advance_groups(runtime, members, collect, can_continue)
        if backfill and (
            checked
            or current.height != saved.height
            or (earliest_check is not None and earliest_check < observed_hour)
        ):
            store.save_backfill(
                runtime,
                pl.concat([
                    current,
                    pl.DataFrame(
                        [
                            (
                                page,
                                talk,
                                head,
                                parser_contract,
                                charted,
                                alias_checked_at,
                                version,
                            )
                            for (page, talk, head, version), charted in checked
                        ],
                        schema=store.BACKFILL_SCHEMA,
                        orient="row",
                    ),
                ]).with_columns(
                    pl.lit(alias_checked_at).alias("parser_checked_at"),
                ),
            )
