"""Verify the edit that introduced an active maintenance tag."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from itertools import pairwise, zip_longest
from typing import TYPE_CHECKING

from data.alert_metadata import TagRevision
from shared.alert_sources import ARTICLE_FLAGS
from shared.sources.quarry.revisions import (
    RevisionWindow,
    bounded_page_revisions,
)
from shared.sources.revisions import (
    mark_revision_hidden,
    read_revision_contents,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot import Page
    from pywikibot.site import BaseSite

    from data.alert_metadata import AlertEvidence, AlertMetadata
    from shared.sources.revisions import RevisionContent

type TagParser = Callable[
    [Page, RevisionContent, str], tuple[AlertEvidence, ...]
]

_INITIAL_REVISIONS = 3
_RECENT_REVISIONS = 16
_DATED_REVISIONS = 12
_DEEP_REVISIONS = 513
_DEEP_OFFSETS = (16, 32, 64, 128, 256, 512)
_MAX_HISTORY_BODIES = 320
_MAX_HISTORY_BYTES = 12 * 1024 * 1024
_UNKNOWN_REVISION_SIZE = 64 * 1024


@dataclass(frozen=True, slots=True)
class ActiveTag:
    """A distinct direct tag parsed from the current page revision."""

    page: Page
    evidence: AlertEvidence
    current: RevisionContent
    link_updated_at: dt.datetime | None


def _date_windows(tag: ActiveTag) -> tuple[RevisionWindow, ...]:
    """Choose indexed history ranges from the tag or category update.

    Returns:
        Bounded dated ranges, stopping at the current verified head.
    """
    page_id, head = tag.current.page_id, tag.current.timestamp
    windows = []
    if tag.link_updated_at is not None:
        end = min(head, tag.link_updated_at + dt.timedelta(minutes=30))
        start = tag.link_updated_at - dt.timedelta(days=2)
        if start <= end:
            windows.append(RevisionWindow(page_id, end, start))
    stamp = (
        tag.evidence.started_at.date().isoformat()
        if tag.evidence.started_at is not None
        else tag.evidence.started_on
    )
    if stamp:
        start = dt.datetime.fromisoformat(
            f"{stamp}-01" if len(stamp) == len("2026-11") else stamp,
        ).replace(
            tzinfo=dt.UTC,
        )
        if len(stamp) == len("2026-11"):
            month_end = (start.replace(day=28) + dt.timedelta(days=4)).replace(
                day=1,
            )
            for offset in range(0, (month_end - start).days, 7):
                first = start + dt.timedelta(days=offset)
                end = min(first + dt.timedelta(days=7), month_end, head)
                if first <= end:
                    windows.append(RevisionWindow(page_id, end, first))
        else:
            end = min(start + dt.timedelta(days=2), head)
            first = start - dt.timedelta(days=1)
            if first <= end:
                windows.append(RevisionWindow(page_id, end, first))
    return tuple(windows)


def _same_tag(mark: AlertEvidence, candidate: AlertEvidence) -> bool:
    """Establish that a candidate is the same directly observed tag.

    Returns:
        A match on type, participants in the proposal and containing
        section.
    """
    same_location = (
        mark.topic_id == candidate.topic_id
        if mark.topic_id and candidate.topic_id
        else mark.section == candidate.section
    )
    if mark.identity[:3] != candidate.identity[:3] or not same_location:
        return False
    # Article flag dates can change while the tag stays active.
    return mark.kind in ARTICLE_FLAGS or (
        (
            mark.started_on is None
            or candidate.started_on is None
            or mark.started_on == candidate.started_on
        )
        and (
            mark.started_at is None
            or candidate.started_at is None
            or mark.started_at == candidate.started_at
        )
    )


@dataclass(frozen=True, slots=True)
class _Parsed:
    """A historical body replaced by checked parser evidence."""

    page_id: int
    parent_id: int | None
    tags: dict[str, tuple[AlertEvidence, ...]]


type _Contents = dict[int, RevisionContent | _Parsed | None]


class _History:
    """Resolve prior tag evidence from verified public history."""

    def __init__(
        self,
        site: BaseSite,
        tags: list[ActiveTag],
        parse: TagParser,
        facts: AlertMetadata,
    ) -> None:
        """Select current titles and tag parsers for each page."""
        self.site = site
        self.facts = facts
        self.parse = parse
        self.heads = {tag.current.page_id: tag.current for tag in tags}
        self.titles = {tag.current.page_id: tag.page.title() for tag in tags}
        self.kinds: dict[int, set[str]] = {}
        self.contents: _Contents = {}
        self.fresh: set[int] = set()
        for tag in tags:
            self.kinds.setdefault(tag.current.page_id, set()).add(
                tag.evidence.kind
            )
            self.contents[tag.current.revision_id] = tag.current

    def evidence(
        self, tag: ActiveTag, revision: RevisionContent | _Parsed
    ) -> tuple[AlertEvidence, ...]:
        """Return historical or freshly resolved tag evidence."""
        kind = tag.evidence.kind
        if isinstance(revision, _Parsed):
            return revision.tags[kind]
        return self.parse(tag.page, revision, kind)

    def windows(
        self,
        requested: list[RevisionWindow],
        limit: int,
    ) -> dict[RevisionWindow, list[TagRevision]]:
        """Select public rows once per head and reconciliation period.

        Returns:
            Recent or dated observations in Replica order. A hidden
            revision forces a fresh visibility check on the next pass.
        """
        selections = {}
        missing = {}
        for window in dict.fromkeys(requested):
            head = self.heads[window.page_id]
            parser = self.facts.observation(
                head, f"history:1:{limit}:{window.start}:{window.end}"
            )
            rows = self.facts.saved_history(head, parser)
            if rows is None:
                missing[window] = parser
            else:
                selections[window] = rows
        if missing:
            fresh = bounded_page_revisions(
                self.site, list(missing), limit=limit
            )
            for window, parser in missing.items():
                rows = [
                    TagRevision(
                        row.page_id,
                        row.revision_id,
                        row.parent_id,
                        row.timestamp,
                        row.size,
                        row.text_visible,
                        row.author if row.text_visible else None,
                    )
                    for row in fresh[window]
                ]
                if all(row.text_visible for row in rows):
                    self.facts.retain_history(
                        self.heads[window.page_id], parser, rows
                    )
                self.fresh.update(row.revision_id for row in rows)
                selections[window] = rows
        return {window: selections[window] for window in requested}

    def _reuse(self, row: TagRevision) -> None:
        """Apply visibility before considering any saved parse."""
        identifier = row.revision_id
        if not row.text_visible:
            if self.contents.get(identifier, True) is not None:
                mark_revision_hidden(self.site, identifier)
            self.contents[identifier] = None
            return
        if identifier in self.contents:
            return
        title = self.titles[row.page_id]
        tags = {}
        for kind in self.kinds[row.page_id]:
            saved = self.facts.saved_tags(row, title, kind)
            if saved is None:
                return
            tags[kind] = saved
        self.contents[identifier] = _Parsed(row.page_id, row.parent_id, tags)

    def _needed(self, group: list[TagRevision]) -> list[TagRevision]:
        """Stop a linear trace at a known absence or visibility gap.

        Returns:
            The prefix whose parent transitions may need checking.
        """
        for index, row in enumerate(group):
            head = self.heads[row.page_id]
            if (row.timestamp, row.revision_id) > (
                head.timestamp,
                head.revision_id,
            ):
                continue
            saved = self.contents.get(row.revision_id)
            if not row.text_visible or (
                isinstance(saved, _Parsed) and not any(saved.tags.values())
            ):
                return group[:index]
        return group

    def load(
        self,
        histories: list[list[TagRevision]],
        budget: list[int],
        *,
        parents: bool = True,
        limit: int | None = None,
    ) -> None:
        """Request only missing public bodies."""
        rows = {row.revision_id: row for group in histories for row in group}
        for row in rows.values():
            self._reuse(row)
        selected = [group[:limit] for group in histories]
        if parents:
            selected = [self._needed(group) for group in selected]
        pending = _revision_ids(
            selected,
            self.contents,
            budget,
            parents=parents,
        )
        metadata = {
            identifier: {
                "title": self.titles[row.page_id],
                "revision_id": identifier,
                "page_id": row.page_id,
                "timestamp": row.timestamp,
                "parent_id": row.parent_id,
                "text_visible": row.text_visible,
            }
            for identifier in pending
            if identifier in self.fresh
            and (row := rows.get(identifier)) is not None
        }
        if metadata:
            self.contents.update(
                read_revision_contents(
                    self.site, list(metadata), metadata=metadata
                )
            )
        # Revalidate missing bodies outside freshly observed windows.
        outside = [
            identifier for identifier in pending if identifier not in metadata
        ]
        if outside:
            self.contents.update(read_revision_contents(self.site, outside))


def _revision_ids(
    histories: list[list[TagRevision]],
    contents: _Contents,
    budget: list[int],
    *,
    parents: bool = True,
) -> list[int]:
    """Budget exact child and parent reads across pages.

    Returns:
        Distinct revision IDs whose content is not already available.
    """
    sizes = {
        row.revision_id: row.size for history in histories for row in history
    }
    pending = {}
    for step in zip_longest(*histories):
        for row in step:
            if row is None or not row.text_visible:
                continue
            identifiers = (
                (row.revision_id, row.parent_id)
                if parents
                else (row.revision_id,)
            )
            for identifier in identifiers:
                if (
                    not identifier
                    or identifier in contents
                    or identifier in pending
                ):
                    continue
                size = (
                    sizes.get(identifier, row.size) or _UNKNOWN_REVISION_SIZE
                )
                if budget[0] and size <= budget[1]:
                    pending[identifier] = None
                    budget[0] -= 1
                    budget[1] -= size
    return list(pending)


def _trace_tag(  # ruff: ignore[too-many-return-statements]
    tag: ActiveTag,
    history: list[TagRevision],
    selected: _History,
    *,
    from_head: bool = False,
) -> tuple[TagRevision | None, bool]:
    """Trace matching direct evidence to its exact parent transition.

    Returns:
        Introducing edit if verified, and whether earlier evidence may
        still establish the opening. A restoration dates the active
        placement when its parent lacks the mark.
    """
    if not history:
        return None, True
    expected = tag.current.revision_id if from_head else history[0].revision_id
    mark = tag.evidence
    for row in history:
        if (row.timestamp, row.revision_id) > (
            tag.current.timestamp,
            tag.current.revision_id,
        ):
            continue
        child = selected.contents.get(row.revision_id)
        if row.revision_id != expected:
            return None, True
        if (
            not row.text_visible
            or child is None
            or child.page_id != row.page_id
            or child.parent_id != row.parent_id
        ):
            return None, False
        if not any(
            _same_tag(mark, item) for item in selected.evidence(tag, child)
        ):
            return None, False
        parent_id = row.parent_id
        parent = selected.contents.get(parent_id) if parent_id else None
        if parent_id != 0 and (
            parent is None or parent.page_id != row.page_id
        ):
            return None, False
        previous = selected.evidence(tag, parent) if parent else ()
        if any(_same_tag(mark, item) for item in previous):
            expected = parent_id
            continue
        if any(item.section == mark.section for item in previous):
            return None, False
        return row, False
    return None, True


def _history_windows(
    windows: set[RevisionWindow],
    limit: int,
    selected: _History,
) -> dict[RevisionWindow, list[TagRevision]]:
    """Load bounded metadata including the last candidate's parent.

    Returns:
        Newest-first source rows by requested window.
    """
    order = sorted(
        windows, key=lambda item: (item.end, item.page_id), reverse=True
    )
    if not order:
        return {}
    return selected.windows(order, limit + 1)


def _recent_openings(
    tags: list[ActiveTag], selected: _History, budget: list[int]
) -> tuple[dict[int, TagRevision], set[int]]:
    """Check a short prefix before spending reads on longer histories.

    Returns:
        Verified openings and positions still eligible for older probes.
    """
    windows = [
        RevisionWindow(tag.current.page_id, tag.current.timestamp)
        for tag in tags
    ]
    histories = _history_windows(set(windows), _RECENT_REVISIONS, selected)
    result = {}
    pending = set(range(len(tags)))
    for depth in (_INITIAL_REVISIONS, _RECENT_REVISIONS):
        if not pending:
            break
        needed = {windows[index] for index in pending}
        selected.load(
            [rows for window, rows in histories.items() if window in needed],
            budget,
            limit=depth,
        )
        for index in sorted(pending):
            opening, search_older = _trace_tag(
                tags[index],
                histories[windows[index]][:depth],
                selected,
                from_head=True,
            )
            if opening is not None:
                result[index] = opening
            if not search_older:
                pending.remove(index)
    return result, pending


def _sample_state(
    tag: ActiveTag,
    row: TagRevision,
    selected: _History,
) -> bool | None:
    """Check the direct mark in a particular readable revision.

    Returns:
        Presence, absence, or unknown if the exact revision is
        unavailable.
    """
    child = selected.contents.get(row.revision_id)
    if (
        not row.text_visible
        or child is None
        or child.page_id != tag.current.page_id
        or child.parent_id != row.parent_id
    ):
        return None
    return any(
        _same_tag(tag.evidence, item) for item in selected.evidence(tag, child)
    )


def _brackets(
    candidates: dict[int, tuple[ActiveTag, list[TagRevision]]],
    sampled: dict[int, tuple[int, ...]],
    selected: _History,
) -> tuple[dict[int, tuple[int, int]], dict[int, TagRevision]]:
    """Locate an absent mark or the verified creation revision.

    Returns:
        Pairs to refine and placements at creation. A missing sample
        stops the search before either conclusion can be drawn.
    """
    result = {}
    creations = {}
    for index, offsets in sampled.items():
        tag, rows = candidates[index]
        present = 0
        for offset in offsets:
            state = _sample_state(tag, rows[offset], selected)
            if state is None:
                break
            if state is False:
                result[index] = (present, offset)
                break
            present = offset
        else:
            first = rows[present]
            if first.parent_id == 0 and all(
                child.text_visible and child.parent_id == parent.revision_id
                for child, parent in pairwise(rows)
            ):
                opening, _ = _trace_tag(tag, [first], selected)
                if opening is not None:
                    creations[index] = opening
    return result, creations


def _refine(
    candidates: dict[int, tuple[ActiveTag, list[TagRevision]]],
    brackets: dict[int, tuple[int, int]],
    selected: _History,
    budget: list[int],
) -> dict[int, TagRevision]:
    """Refine sampled intervals and verify the exact parent transition.

    Returns:
        Introductions for readable, directly adjacent revisions only.
    """
    pending = brackets.copy()
    result = {}
    while pending:
        middle = {
            index: (present + absent) // 2
            for index, (present, absent) in pending.items()
            if absent - present > 1
        }
        selected.load(
            [[candidates[i][1][j]] for i, j in middle.items()],
            budget,
            parents=False,
        )
        following = {}
        for index, (present, absent) in pending.items():
            tag, rows = candidates[index]
            if index in middle:
                offset = middle[index]
                state = _sample_state(tag, rows[offset], selected)
                if state is not None:
                    following[index] = (
                        (offset, absent) if state else (present, offset)
                    )
            elif rows[present].parent_id == rows[absent].revision_id:
                opening, _ = _trace_tag(tag, [rows[present]], selected)
                if opening is not None:
                    result[index] = opening
        pending = following
    return result


def _deep_openings(
    tags: list[ActiveTag],
    unresolved: set[int],
    selected: _History,
    budget: list[int],
) -> dict[int, TagRevision]:
    """Find older additions behind recent edits.

    Sparse probes find candidate intervals. A verified adjacent pair
    or an explicit first revision dates a matching tag addition. Probes
    cannot establish uninterrupted presence in every intervening edit.

    Returns:
        A verified tag addition for each resolved input position.
    """
    if not unresolved or not all(budget):
        return {}
    windows = {
        index: RevisionWindow(
            tags[index].current.page_id, tags[index].current.timestamp
        )
        for index in sorted(unresolved)
    }
    metadata = selected.windows(list(windows.values()), _DEEP_REVISIONS)
    candidates = {}
    sampled = {}
    for index, window in windows.items():
        tag = tags[index]
        rows = [
            row
            for row in metadata[window]
            if (row.timestamp, row.revision_id)
            <= (tag.current.timestamp, tag.current.revision_id)
        ]
        if (
            len(rows) <= _RECENT_REVISIONS
            or rows[0].revision_id != tag.current.revision_id
        ):
            continue
        candidates[index] = (tag, rows)
        sampled[index] = tuple(
            dict.fromkeys(
                min(offset, len(rows) - 1) for offset in _DEEP_OFFSETS
            )
        )
    selected.load(
        [
            [candidates[i][1][j] for j in offsets]
            for i, offsets in sampled.items()
        ],
        budget,
        parents=False,
    )
    brackets, openings = _brackets(candidates, sampled, selected)
    openings.update(_refine(candidates, brackets, selected, budget))
    return openings


def find_tag_openings(
    site: BaseSite,
    tags: list[ActiveTag],
    parse: TagParser,
    *,
    facts: AlertMetadata,
) -> dict[int, TagRevision]:
    """Find verified introductions of current tags by input position.

    Args:
        site: Source site for replica metadata and immutable revision
        text.
        tags: Direct tags needing date or author evidence.
        parse: Parser for a tag type in one readable revision.
        facts: Reusable observations for verified public bodies.

    Returns:
        Exact introducing edits, omitting tags with unavailable or
        ambiguous histories.
    """
    if not tags:
        return {}
    budget = [_MAX_HISTORY_BODIES, _MAX_HISTORY_BYTES]
    selected = _History(site, tags, parse, facts)
    recent_budget = [limit * 3 // 4 for limit in budget]
    result, unresolved = _recent_openings(tags, selected, recent_budget)
    for index, available in enumerate(recent_budget):
        budget[index] -= budget[index] * 3 // 4 - available
    dated = {index: _date_windows(tags[index]) for index in unresolved}
    date_budget = [limit * 2 // 3 for limit in budget]
    historic = _history_windows(
        {window for group in dated.values() for window in group},
        _DATED_REVISIONS,
        selected,
    )
    selected.load(list(historic.values()), date_budget, limit=_DATED_REVISIONS)
    for index, available in enumerate(date_budget):
        budget[index] -= budget[index] * 2 // 3 - available
    for index in sorted(unresolved):
        openings = [
            opening
            for window in dated[index]
            if (
                opening := _trace_tag(
                    tags[index],
                    historic[window][:_DATED_REVISIONS],
                    selected,
                )[0]
            )
            is not None
        ]
        if openings:
            result[index] = max(
                openings, key=lambda row: (row.timestamp, row.revision_id)
            )
    result.update(
        _deep_openings(
            tags,
            unresolved - result.keys(),
            selected,
            budget,
        )
    )
    return result
