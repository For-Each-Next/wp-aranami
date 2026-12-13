"""Read signed requests on Chinese Wikipedia's central merge board.

Board revisions 94382207 and 95887354 establish the monthly list, plain
links, redirect-preserving querylinks, batch syntax and closure markers.
https://zh.wikipedia.org/w/index.php?oldid=95887354
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from html import unescape
from itertools import pairwise
from typing import TYPE_CHECKING

import mwparserfromhell
from mwparserfromhell.nodes import (
    Comment,
    Heading,
    HTMLEntity,
    Template,
    Text,
    Wikilink,
)
from mwparserfromhell.wikicode import Wikicode
from pywikibot import Page
from pywikibot.site import Namespace

from data.alert_metadata import AlertEvidence
from shared.support.wikitext import clean_value
from tasks.zhwiki.alert_evidence import (
    _linked_page,
    _local_page,
    _name,
)
from tasks.zhwiki.reviews import (
    _SIGNATURE,
    _discussion_text,
    _section_anchors,
    _signature_user,
    _timestamp,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator

    from pywikibot.site import BaseSite

    from data.alert_metadata import Direction
    from shared.sources.wiki import SourcePage

_REQUESTS_HEADING = re.compile(r"建[議议]合[併并]的[條条]目")
_MONTH_HEADING = re.compile(r"[0-9]{4}年\s*(?:0?[1-9]|1[0-2])月")
_REQUESTS_LEVEL = 2
_MONTH_LEVEL = 3
_BULLET = re.compile(r"(\*+[:#;]*)[ \t]*(.*)", re.DOTALL)
_ARROWS = {"→", "⟶", "->"}
_SEPARATORS = {"、", "\uff0c", ",", "和", "及", "與", "与"}
_DISCUSSION_LABELS = {"討論", "讨论", "討論頁", "讨论页"}
_EMPTY_PARENS = re.compile(r"\(\s*\)|\uff08\s*\uff09")
_SIGNATURE_PUNCTUATION = " \t\n()-—\uff08\uff09_='·☆★☎"
_MIN_PARTICIPANTS = 2
_MAX_REASON = 500


@dataclass(frozen=True, slots=True)
class _Notice:
    """Read the evidence attached to a list item or batch."""

    started_at: dt.datetime | None = None
    nominator: str | None = None
    reason: str | None = None
    discussion: str | None = None
    closed_at: dt.datetime | None = None


def _lines(code: Wikicode) -> Iterator[str]:
    """Split wikitext lines at top-level line breaks.

    Yields:
        Line text with comments omitted and nested nodes intact.
    """
    pending: list[str] = []
    for node in code.nodes:
        if isinstance(node, Text):
            first, *following = str(node).split("\n")
            pending.append(first)
            if following:
                yield "".join(pending)
                yield from following[:-1]
                pending = [following[-1]]
        elif not isinstance(node, Comment):
            pending.append(str(node))
    yield "".join(pending)


def _batches(code: Wikicode) -> Iterator[list[tuple[str, Wikicode]]]:
    """Group each top-level list entry with its nested bullets.

    Yields:
        Ordered list markers and content for one entry and its replies.
    """
    batch: list[tuple[str, Wikicode]] = []
    for line in _lines(code):
        if (found := _BULLET.fullmatch(line)) is None:
            continue
        marker, body = found.groups()
        if marker == "*" and batch:
            yield batch
            batch = []
        if marker == "*" or batch:
            batch.append((marker, mwparserfromhell.parse(body)))
    if batch:
        yield batch


def _linked_subject(node: object, board: Page) -> str | None:
    """Read the underlying destination of a participant link.

    Returns:
        Canonical local page title with its fragment, when supplied.
    """
    page = None
    if isinstance(node, Wikilink):
        page = _local_page(str(node.title), board)
    elif (
        isinstance(node, Template)
        and _name(node, board) == "Querylink"
        and node.has("1")
    ):
        page = _linked_page(node.get("1").value, board)
    if page is not None and page.title(with_section=False) != board.title():
        return page.title()
    return None


def _participants(
    code: Wikicode,
    board: Page,
) -> tuple[tuple[str, ...], tuple[str, ...], Wikicode] | None:
    """Read the initial list of linked pages and its optional arrow.

    Returns:
        The titles on each side and the remaining request text.
    """
    left: list[str] = []
    right: list[str] = []
    side = left
    needs_title = True
    end = 0
    for index, node in enumerate(code.nodes):
        if isinstance(node, Comment):
            continue
        if isinstance(node, Text | HTMLEntity):
            separator = unescape(str(node)).strip()
            if not separator:
                continue
            if needs_title:
                break
            if separator in _ARROWS and side is left:
                side = right
            elif separator not in _SEPARATORS:
                break
            needs_title = True
        elif needs_title and (title := _linked_subject(node, board)):
            side.append(title)
            end = index + 1
            needs_title = False
        else:
            break
    pages = {title.split("#", 1)[0] for title in left + right}
    if needs_title or len(pages) < _MIN_PARTICIPANTS:
        return None
    return tuple(left), tuple(right), Wikicode(code.nodes[end:])


def _signed_opening(code: Wikicode) -> tuple[Wikicode, _Notice]:
    """Read the list item's own signature outside quoted markup.

    Returns:
        Visible opening text and any identified timestamp and signatory.
    """
    text = _discussion_text(code).rstrip()
    signature = next(reversed(list(_SIGNATURE.finditer(text))), None)
    if signature is None or signature.end() != len(text):
        return mwparserfromhell.parse(text), _Notice()
    stamped = _timestamp(signature)
    if stamped is None:
        return mwparserfromhell.parse(text), _Notice()
    lead = mwparserfromhell.parse(text[: signature.start()])
    author = None
    start = len(lead.nodes)
    for index, node in reversed(list(enumerate(lead.nodes))):
        link_author = (
            _signature_user(unescape(str(node)))
            if isinstance(node, Wikilink)
            else None
        )
        if link_author and author in {None, link_author}:
            author = link_author
            start = index
        elif author and str(node).strip(_SIGNATURE_PUNCTUATION):
            break
    if author is None:
        return mwparserfromhell.parse(text), _Notice()
    notice = _Notice(dt.datetime.fromisoformat(stamped), author)
    return Wikicode(lead.nodes[:start]), notice


def _notice(code: Wikicode, board: Page) -> _Notice:
    """Read an opening signature, reason and explicit discussion link.

    Returns:
        Date, nominator and linked discussion where each is present.
    """
    lead, signed = _signed_opening(code)
    discussion = None
    for link in lead.filter_wikilinks():
        if clean_value(link.text) not in _DISCUSSION_LABELS:
            continue
        target = _local_page(str(link.title), board)
        if target is None or not (
            target.namespace() == Namespace.PROJECT
            or (
                target.isTalkPage()
                and target.namespace() != Namespace.USER_TALK
            )
        ):
            continue
        if target.section():
            discussion = target.title()
        lead.replace(link, "", recursive=True)
    reason = _EMPTY_PARENS.sub("", clean_value(lead) or "")
    reason = reason.lstrip(" :\uff1a").rstrip(" -—")
    return replace(
        signed,
        reason=reason[:_MAX_REASON] or None,
        discussion=discussion,
    )


def _completion(
    replies: Iterable[Wikicode], board: Page, started: dt.datetime
) -> dt.datetime | None:
    """Find signed completion markers at the start of replies.

    Returns:
        The first explicit completion time following the proposal.
    """
    stamps = []
    for code in replies:
        first = next((node for node in code.nodes if str(node).strip()), None)
        if isinstance(first, Template) and _name(first, board) == "Done":
            stamp = _signed_opening(code)[1].started_at
            if stamp is not None and stamp >= started:
                stamps.append(stamp)
    return min(stamps, default=None)


def _proposals(
    batch: list[tuple[str, Wikicode]],
    board: Page,
) -> Iterator[tuple[tuple[str, ...], tuple[str, ...], _Notice]]:
    """Read one direct request or its batch's listed proposals.

    Yields:
        Each proposal's participants and signed opening or closure.
    """
    _, head = batch[0]
    replies = batch[1:]
    if direct := _participants(head, board):
        left, right, body = direct
        notice = _notice(body, board)
        if notice.started_at is not None:
            closing = (
                code for marker, code in replies if marker in {"**", "*:"}
            )
            yield (
                left,
                right,
                replace(
                    notice,
                    closed_at=_completion(closing, board, notice.started_at),
                ),
            )
        return
    shared = _notice(head, board)
    shared_replies = [code for marker, code in replies if marker == "*:"]
    children = [index for index, (mark, _) in enumerate(batch) if mark == "**"]
    for index, following in pairwise([*children, len(batch)]):
        child = _participants(batch[index][1], board)
        if child is None:
            continue
        left, right, body = child
        notice = _notice(body, board)
        signed = notice if notice.started_at else shared
        if signed.started_at:
            closing = shared_replies + [
                code
                for marker, code in batch[index + 1 : following]
                if marker in {"***", "**:"}
            ]
            yield (
                left,
                right,
                replace(
                    signed,
                    reason=notice.reason or shared.reason,
                    discussion=notice.discussion or shared.discussion,
                    closed_at=_completion(closing, board, signed.started_at),
                ),
            )


def _related(
    left: tuple[str, ...],
    right: tuple[str, ...],
) -> Iterator[tuple[str, Direction, tuple[str, ...]]]:
    """Project each proposal relative to each linked subject.

    Yields:
        Subject title, direction and related titles for that subject.
    """
    if right:
        for title in left:
            yield title.split("#", 1)[0], "to", right
        for title in right:
            yield title.split("#", 1)[0], "from", left
    else:
        for title in left:
            subject = title.split("#", 1)[0]
            yield (
                subject,
                "with",
                tuple(
                    other
                    for other in left
                    if other.split("#", 1)[0] != subject
                ),
            )


def parse_merge_board(
    site: BaseSite,
    source: SourcePage,
    *,
    titles: Collection[str] | None = None,
    include_closed: bool = False,
) -> dict[str, tuple[AlertEvidence, ...]]:
    """Match current central merge requests to canonical project titles.

    Args:
        site: Chinese Wikipedia site with title and namespace metadata.
        source: Merge board status and its retained current revision.
        titles: Eligible subjects, or none to index the entire board.
        include_closed: Include proposals with signed completion.

    Returns:
        Signed evidence per participating title, including both
        sides of directed proposals. Each observation keeps its board
        heading and any explicit link to a discussion section.
    """
    if source.revision is None or source.redirect:
        return {}
    board = Page(site, source.title)
    code = mwparserfromhell.parse(source.revision.text)
    anchors = _section_anchors(code)
    selected = frozenset(titles) if titles is not None else None
    result: dict[str, list[AlertEvidence]] = defaultdict(list)
    active = False
    for section in code.get_sections(
        levels=[_REQUESTS_LEVEL, _MONTH_LEVEL],
        flat=True,
        include_lead=False,
    ):
        heading = section.nodes[0]
        if not isinstance(heading, Heading):
            continue
        label = heading.title.strip_code().strip()
        if heading.level == _REQUESTS_LEVEL:
            active = bool(_REQUESTS_HEADING.fullmatch(label))
        elif active and _MONTH_HEADING.fullmatch(label):
            anchor = anchors[id(heading)]
            for batch in _batches(section):
                _record_batch(result, selected, batch, board, anchor)
    return {
        title: selected_items
        for title, items in result.items()
        if (
            selected_items := tuple(
                item
                for item in items
                if include_closed or item.closed_at is None
            )
        )
    }


def _record_batch(
    result: dict[str, list[AlertEvidence]],
    selected: frozenset[str] | None,
    batch: list[tuple[str, Wikicode]],
    board: Page,
    anchor: str,
) -> None:
    """Combine siblings sharing a discussion, direction and outcome."""
    evidence: dict[
        tuple[
            str,
            Direction,
            str,
            dt.datetime | None,
            str | None,
            dt.datetime | None,
        ],
        AlertEvidence,
    ] = {}
    for left, right, notice in _proposals(batch, board):
        discussion = notice.discussion or f"{board.title()}#{anchor}"
        for subject, direction, targets in _related(left, right):
            if selected is not None and subject not in selected:
                continue
            related = tuple(
                title for title in targets if title.split("#", 1)[0] != subject
            )
            if not related:
                continue
            key = (
                subject,
                direction,
                discussion,
                notice.started_at,
                notice.nominator,
                notice.closed_at,
            )
            previous = evidence.get(key)
            if previous is not None:
                evidence[key] = replace(
                    previous,
                    targets=tuple(dict.fromkeys(previous.targets + related)),
                    reason=previous.reason or notice.reason,
                )
                continue
            evidence[key] = AlertEvidence(
                "merge",
                direction=direction,
                targets=tuple(dict.fromkeys(related)),
                discussion_title=discussion,
                section=anchor,
                started_at=notice.started_at,
                nominator=notice.nominator,
                reason=notice.reason,
                discussion_kind="discussion",
                closed_at=notice.closed_at,
                result="completed" if notice.closed_at is not None else None,
            )
    for key, item in evidence.items():
        if item not in result[key[0]]:
            result[key[0]].append(item)
