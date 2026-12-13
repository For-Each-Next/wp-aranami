"""Read active Chinese Wikipedia copyright and AI removal submissions.

CopyvioEntry (77055372) and LLMPRVEntry (95345932) anchor entries to
the submitted title. Their time parameters are removal deadlines.
Use the row's UTC signature for its opening. Prod llm/dated (95840185)
records the tag's own UTC timestamp and supporting reason.
See https://zh.wikipedia.org/w/index.php?oldid=REVISION.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from contextlib import suppress
from html import unescape
from typing import TYPE_CHECKING

import mwparserfromhell
from mwparserfromhell.nodes import Comment, Heading, Tag, Template, Text
from pywikibot import Page
from pywikibot.site import Namespace

from data.alert_metadata import AlertEvidence
from shared.review_sources import AI_BOARD, COPYVIO_BOARD
from shared.support.templates import active_templates
from tasks.zhwiki.alert_evidence import (
    _local_page,
    _name,
    _opening_signature,
    _params,
    _sections,
    _text,
)
from tasks.zhwiki.reviews import _discussion_text

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence

    from mwparserfromhell.nodes import Node
    from mwparserfromhell.wikicode import Wikicode
    from pywikibot.site import BaseSite

    from shared.sources.wiki import SourcePage

SUBMISSION_BOARDS = {
    "copyvio": COPYVIO_BOARD,
    "llmprod": AI_BOARD,
}
_ENTRY_NAMES = {"copyvio": "CopyvioEntry", "llmprod": "LLMPRVEntry"}
_DATE_HEADING = re.compile(r"(?:[0-9]{4}年\s*)?[0-9]{1,2}月\s*[0-9]{1,2}日")
_STRUCK = {"del", "s", "strike"}
_LLMPROD_TAG = re.compile(
    r"(?:(?i:template|模板)\s*:\s*)?[Pp]rod llm/dated",
)


def _line_tail(nodes: Sequence[Node], start: int) -> Wikicode:
    """Return the rest of the entry's own line for signature parsing."""
    parts = []
    for index in range(start, len(nodes)):
        before, end, _ = str(nodes[index]).partition("\n")
        parts.append(before)
        if end:
            break
    return mwparserfromhell.parse("".join(parts))


def _entry_rows(
    section: Wikicode,
) -> Iterator[tuple[Template, Wikicode, bool]]:
    """Yield first-level list entries, including visibly struck entries.

    A struck entry still occupies its generated anchor. Nested replies,
    quoted rows and comments never introduce a new submission.
    """
    after_bullet = False
    nodes = section.nodes
    for index, node in enumerate(nodes):
        if isinstance(node, Tag) and node.wiki_markup == "*":
            after_bullet = index == 0 or str(nodes[index - 1]).endswith("\n")
        elif after_bullet:
            if isinstance(node, Comment) or (
                isinstance(node, Text)
                and not str(node).strip()
                and "\n" not in str(node)
            ):
                continue
            after_bullet = False
            if isinstance(node, Template):
                yield node, _line_tail(nodes, index + 1), False
            elif (
                isinstance(node, Tag)
                and node.contents
                and str(node.tag).lower() in _STRUCK
            ):
                for entry in node.contents.filter_templates(recursive=False):
                    yield entry, mwparserfromhell.parse(""), True


def parse_submissions(
    site: BaseSite,
    kind: str,
    source: SourcePage,
    *,
    titles: Collection[str] | None = None,
) -> dict[str, tuple[AlertEvidence, ...]]:
    """Read signed case openings from the live submission board.

    Args:
        site: Chinese Wikipedia title and namespace configuration.
        kind: Copyright verification or AI presumptive removal.
        source: The retained current version of that workflow's board.
        titles: Eligible subjects, or none to index the entire board.
            Supply current tag candidates for AI removal because its
            list can retain dismissed or deleted entries.

    Returns:
        Active-looking cases keyed by canonical subject title. Marked
        closures and duplicate reports of an opening are excluded.
    """
    revision = source.revision
    entry_name = _ENTRY_NAMES.get(kind)
    if source.redirect or revision is None or entry_name is None:
        return {}
    board = Page(site, source.title)
    entries: dict[str, list[AlertEvidence]] = defaultdict(list)
    used_anchors: set[str] = set()
    code = mwparserfromhell.parse(revision.text)
    for day_anchor, section in _sections(code):
        heading = section.nodes[0] if section.nodes else None
        if not isinstance(heading, Heading) or not _DATE_HEADING.fullmatch(
            heading.title.strip_code().strip(),
        ):
            continue
        for node, signature, struck in _entry_rows(section):
            if _name(node, board) != entry_name:
                continue
            params = _params(node)
            submitted = str(params.get("1", "")).strip()
            anchor = re.sub(r"[\t\n\f\r _]+", "_", unescape(submitted))
            fragment = day_anchor if anchor in used_anchors else anchor
            used_anchors.add(anchor)
            if struck or str(params.get("invalid", "")).strip():
                continue
            page = _local_page(submitted, board)
            if (
                page is None
                or "#" in submitted
                or (kind == "llmprod" and page.namespace() != Namespace.MAIN)
            ):
                continue
            title = page.title(with_section=False)
            if titles is not None and title not in titles:
                continue
            started_at, nominator = _opening_signature(
                _discussion_text(signature),
            )
            if (
                started_at is None
                or started_at > revision.timestamp
                or any(
                    case.started_at == started_at
                    and case.nominator == nominator
                    for case in entries[title]
                )
            ):
                continue
            entries[title].append(
                AlertEvidence(
                    kind,
                    started_at=started_at,
                    nominator=nominator,
                    discussion_title=f"{source.title}#{fragment}",
                    discussion_kind="discussion",
                    section=fragment,
                )
            )
    return {title: tuple(cases) for title, cases in entries.items()}


def parse_llmprod(text: str) -> AlertEvidence | None:
    """Read the opening and reason from the applied AI deletion tag.

    Returns:
        The tag with its documented timestamp precision and optional
        reason. A literal example or unsubstituted wrapper is excluded.
    """
    code = mwparserfromhell.parse(text)
    for template in active_templates(code):
        name = re.sub(r"[ _]+", " ", str(template.name).strip().lstrip(": "))
        if not _LLMPROD_TAG.fullmatch(name) or any(
            isinstance(parent, Template)
            or (isinstance(parent, Tag) and str(parent.tag).lower() in _STRUCK)
            for parent in code.get_ancestors(template)
        ):
            continue
        params = _params(template)
        if _text(params, "demo") == "yes":
            continue
        timestamp = _text(params, "timestamp") or ""
        started_at = None
        if re.fullmatch(r"[0-9]{14}", timestamp):
            with suppress(ValueError):
                started_at = dt.datetime.strptime(
                    timestamp,
                    "%Y%m%d%H%M%S",
                ).replace(tzinfo=dt.UTC)
        key = next(
            (key for key in ("concern", "reason") if key in params), "1"
        )
        return AlertEvidence(
            "llmprod",
            started_at=started_at,
            reason=_text(params, key),
        )
    return None


def match_llmprod_submission(
    cases: tuple[AlertEvidence, ...],
    tag_evidence: AlertEvidence,
) -> tuple[AlertEvidence, ...]:
    """Match the current tag to the first report filed after tagging.

    The workflow tags the article first. Board signatures record minutes
    and can therefore appear earlier in the tag's own minute.

    Returns:
        At most one matching board case. A missing tag timestamp or tied
        opening leaves multiple possible rounds unresolved.
    """
    if tag_evidence.started_at is None:
        return cases if len(cases) == 1 else ()
    minute = tag_evidence.started_at.replace(second=0, microsecond=0)
    openings = [
        (case.started_at, case)
        for case in cases
        if case.started_at is not None and case.started_at >= minute
    ]
    if not openings:
        return ()
    earliest = min(stamp for stamp, _ in openings)
    matches = tuple(case for stamp, case in openings if stamp == earliest)
    return matches if len(matches) == 1 else ()
