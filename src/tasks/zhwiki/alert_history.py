"""Verify the edit that introduced an active maintenance tag."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from itertools import zip_longest
from typing import TYPE_CHECKING

from shared.sources.quarry.revisions import (
    RevisionWindow,
    bounded_page_revisions,
)
from shared.sources.revisions import read_revision_contents

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot import Page
    from pywikibot.site import BaseSite

    from shared.sources.quarry.revisions import PageRevision
    from shared.sources.revisions import RevisionContent
    from tasks.zhwiki.alert_evidence import AlertEvidence

type TagParser = Callable[[Page, str, str], tuple[AlertEvidence, ...]]

_RECENT_REVISIONS = 16
_DATED_REVISIONS = 12
_DEEP_REVISIONS = 513
_DEEP_OFFSETS = (16, 32, 64, 128, 256, 512)
_MAX_HISTORY_BODIES = 320
_MAX_HISTORY_BYTES = 12 * 1024 * 1024
_UNKNOWN_REVISION_SIZE = 64 * 1024
_RESTORED = re.compile(
    r"^(?:revert(?:ed|ing)?\b|undid\b|restor(?:e|ed)\b|import(?:ed)?\b|"
    r"已?回退|已?撤[銷销]|已?[還还]原|[導导]入)",
    re.IGNORECASE,
)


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
    # A notability date can change while the tag stays active.
    return mark.kind == "notability" or (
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


def _revision_ids(
    histories: list[list[PageRevision]],
    contents: dict[int, RevisionContent | None],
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


def _trace_tag(  # ruff: ignore[complex-structure,too-many-return-statements]
    tag: ActiveTag,
    history: list[PageRevision],
    contents: dict[int, RevisionContent | None],
    parse: TagParser,
    *,
    from_head: bool = False,
) -> tuple[PageRevision | None, bool]:
    """Trace matching direct evidence to its exact parent transition.

    Returns:
        Introducing edit if verified, and whether earlier evidence may
        still establish the opening. An observed gap or a restored tag
        makes an older candidate ambiguous.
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
        child = contents.get(row.revision_id)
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
            _same_tag(mark, item)
            for item in parse(tag.page, child.text, mark.kind)
        ):
            return None, False
        parent_id = row.parent_id
        parent = contents.get(parent_id) if parent_id else None
        if parent_id != 0 and (
            parent is None or parent.page_id != row.page_id
        ):
            return None, False
        previous = parse(tag.page, parent.text, mark.kind) if parent else ()
        if any(_same_tag(mark, item) for item in previous):
            expected = parent_id
            continue
        if any(item.section == mark.section for item in previous):
            return None, False
        if row.comment and _RESTORED.match(row.comment.strip()):
            return None, False
        return row, False
    return None, True


def _read_histories(
    site: BaseSite,
    windows: set[RevisionWindow],
    limit: int,
    contents: dict[int, RevisionContent | None],
    budget: list[int],
) -> dict[RevisionWindow, list[PageRevision]]:
    """Load bounded metadata and exact, budgeted historical page bodies.

    Returns:
        Newest-first source rows by requested window.
    """
    order = sorted(
        windows, key=lambda item: (item.end, item.page_id), reverse=True
    )
    histories = bounded_page_revisions(site, order, limit=limit)
    pending = _revision_ids(list(histories.values()), contents, budget)
    if pending:
        contents.update(read_revision_contents(site, pending))
    return histories


def _sample_state(
    tag: ActiveTag,
    row: PageRevision,
    contents: dict[int, RevisionContent | None],
    parse: TagParser,
) -> bool | None:
    """Check the direct mark in a particular readable revision.

    Returns:
        Presence, absence, or unknown if the exact revision is
        unavailable.
    """
    child = contents.get(row.revision_id)
    if (
        not row.text_visible
        or child is None
        or child.page_id != tag.current.page_id
        or child.parent_id != row.parent_id
    ):
        return None
    return any(
        _same_tag(tag.evidence, item)
        for item in parse(tag.page, child.text, tag.evidence.kind)
    )


def _probe(
    site: BaseSite,
    selected: list[list[PageRevision]],
    contents: dict[int, RevisionContent | None],
    budget: list[int],
) -> None:
    """Load sampled revisions within the report budget."""
    pending = _revision_ids(selected, contents, budget, parents=False)
    if pending:
        contents.update(read_revision_contents(site, pending))


def _brackets(
    candidates: dict[int, tuple[ActiveTag, list[PageRevision]]],
    sampled: dict[int, tuple[int, ...]],
    contents: dict[int, RevisionContent | None],
    parse: TagParser,
) -> dict[int, tuple[int, int]]:
    """Locate the newest sampled interval ending in an absent mark.

    Returns:
        Known present and absent indexes. Hidden evidence stops the
        search.
    """
    result = {}
    for index, offsets in sampled.items():
        tag, rows = candidates[index]
        present = 0
        for offset in offsets:
            state = _sample_state(tag, rows[offset], contents, parse)
            if state is None:
                break
            if state is False:
                result[index] = (present, offset)
                break
            present = offset
    return result


def _refine(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    candidates: dict[int, tuple[ActiveTag, list[PageRevision]]],
    brackets: dict[int, tuple[int, int]],
    contents: dict[int, RevisionContent | None],
    budget: list[int],
    *,
    parse: TagParser,
) -> dict[int, PageRevision]:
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
        _probe(
            site,
            [[candidates[i][1][j]] for i, j in middle.items()],
            contents,
            budget,
        )
        following = {}
        for index, (present, absent) in pending.items():
            tag, rows = candidates[index]
            if index in middle:
                offset = middle[index]
                state = _sample_state(tag, rows[offset], contents, parse)
                if state is not None:
                    following[index] = (
                        (offset, absent) if state else (present, offset)
                    )
            elif rows[present].parent_id == rows[absent].revision_id:
                opening, _ = _trace_tag(tag, [rows[present]], contents, parse)
                if opening is not None:
                    result[index] = opening
        pending = following
    return result


def _deep_openings(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    tags: list[ActiveTag],
    unresolved: set[int],
    contents: dict[int, RevisionContent | None],
    budget: list[int],
    *,
    parse: TagParser,
) -> dict[int, PageRevision]:
    """Find older additions behind recent edits.

    Sparse probes find candidate intervals. The verified adjacent pair
    dates a particular matching tag addition. The probes cannot
    establish
    that the tag stayed present in every intervening revision.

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
    metadata = bounded_page_revisions(
        site, windows.values(), limit=_DEEP_REVISIONS
    )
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
    _probe(
        site,
        [
            [candidates[i][1][j] for j in offsets]
            for i, offsets in sampled.items()
        ],
        contents,
        budget,
    )
    brackets = _brackets(candidates, sampled, contents, parse)
    return _refine(site, candidates, brackets, contents, budget, parse=parse)


def find_tag_openings(
    site: BaseSite,
    tags: list[ActiveTag],
    parse: TagParser,
) -> dict[int, PageRevision]:
    """Find verified introductions of current tags by input position.

    Args:
        site: Source site for replica metadata and immutable revision
        text.
        tags: Direct tags needing date or author evidence.
        parse: Parser for a tag type in one readable revision.

    Returns:
        Exact introducing edits, omitting tags with unavailable or
        ambiguous histories.
    """
    if not tags:
        return {}
    budget = [_MAX_HISTORY_BODIES, _MAX_HISTORY_BYTES]
    contents: dict[int, RevisionContent | None] = {
        tag.current.revision_id: tag.current for tag in tags
    }
    dated = [_date_windows(tag) for tag in tags]
    date_budget = [limit // 3 for limit in budget]
    historic = _read_histories(
        site,
        {window for group in dated for window in group},
        _DATED_REVISIONS,
        contents,
        date_budget,
    )
    for index, available in enumerate(date_budget):
        budget[index] -= budget[index] // 3 - available
    recent = [
        RevisionWindow(tag.current.page_id, tag.current.timestamp)
        for tag in tags
    ]
    recent_budget = [limit * 3 // 4 for limit in budget]
    histories = _read_histories(
        site,
        set(recent),
        _RECENT_REVISIONS,
        contents,
        recent_budget,
    )
    for index, available in enumerate(recent_budget):
        budget[index] -= budget[index] * 3 // 4 - available
    result = {}
    unresolved = set()
    for index, (tag, window) in enumerate(zip(tags, recent, strict=True)):
        opening, search_older = _trace_tag(
            tag,
            histories[window],
            contents,
            parse,
            from_head=True,
        )
        if opening is not None:
            result[index] = opening
        elif search_older:
            unresolved.add(index)
    for index in sorted(unresolved):
        openings = [
            opening
            for window in dated[index]
            if (
                opening := _trace_tag(
                    tags[index],
                    historic[window],
                    contents,
                    parse,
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
            site,
            tags,
            unresolved - result.keys(),
            contents,
            budget,
            parse=parse,
        )
    )
    return result
