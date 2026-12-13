"""Match signed Video games WikiProject topic nominations and reviews.

The project procedure (91798272) sends nominations and removals to its
talk page. The Re-Logic opening and signed outcome are in 94443064,
section 78. The 2023 archive (84453432) uses Archive top. The topic box
contract (77999265) defines lead and three columns as the member fields.
Revision 90777350 shows the box beside prose and an accepted-topic tag.
The sitewide board (92600678) is an unlaunched draft with placeholders.
See https://zh.wikipedia.org/w/index.php?oldid=REVISION.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from functools import partial
from typing import TYPE_CHECKING

import mwparserfromhell
from mwparserfromhell.nodes import Heading, Tag, Template, Text
from mwparserfromhell.wikicode import Wikicode
from pywikibot import Page
from pywikibot.site import Namespace

from data.alert_metadata import AlertEvidence
from shared.config import PROJECT_TALK_PAGES
from shared.support.templates import active_templates
from tasks.zhwiki.alert_evidence import (
    _local_page,
    _name,
    _opening_body,
    _params,
    _sections,
    _signer,
)
from tasks.zhwiki.reviews import (
    _SIGNATURE,
    _discussion_text,
    _signature_user,
    _signed_comments,
    _timestamp,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping

    from pywikibot.site import BaseSite

    from data.alert_metadata import AlertMetadata, AlertRows
    from shared.sources.wiki import SourcePage

TOPIC_BOARD = PROJECT_TALK_PAGES["zhwiki"]

_TOPIC_ROOT = "WikiProject:电子游戏/话题"
_POTENTIAL = {"潜在典优话题", "潛在典優話題"}
_TOPIC = r"[话話][题題]"
_GRADES = {
    "ftc": re.compile(rf"(?:典[范範]|特色)(?:[级級])?{_TOPIC}"),
    "gtc": re.compile(rf"[优優]良(?:[级級])?{_TOPIC}"),
}
_PROMOTION = re.compile(
    r"提[名议議]|候[选選]|[参參][选選]|[评評][选選审審]|"
    r"升[为為級级]|[拟擬](?:列|升)|[无無][异異][议議].{0,12}入[选選]",
)
_REVIEW = (
    r"撤[销銷消]|除名|降[级級]|(?:重|[覆複复])[审審]|"
    r"重新[评評][审審选選级級]|[覆複复]核"
)
_CLAUSE = r"[^。!?\uff01\uff1f,\uff0c;\uff1b\n]*"
_REASSESSMENT = re.compile(
    rf"{_TOPIC}{_CLAUSE}(?:{_REVIEW})|(?:{_REVIEW}){_CLAUSE}{_TOPIC}",
)
_ARCHIVE_TEMPLATES = {"archive top", "archive bottom"}
_OUTCOMES = {
    "passed": r"通[过過](?:了)?|入[选選]",
    "failed": r"(?:未|不)通[过過]",
    "ended": r"[结結]束|[关關][闭閉]|[结結]案",
    "withdrawn": r"撤回",
    "removed": r"撤[销銷消]|除名",
    "retained": r"保留",
}
_OUTCOME = "|".join(
    rf"(?P<{result}>{pattern})" for result, pattern in _OUTCOMES.items()
)
_DECISION = re.compile(
    rf"(?:^|[。!?\uff01\uff1f])\s*(?:[:*#]+\s*)?"
    rf"(?:(?:(?:[结結][果论論案]|[总總][结結])\s*[:\uff1a]\s*"
    rf"|(?:本(?:次提名|案|{_TOPIC})|此案)?\s*已)(?:{_OUTCOME})"
    rf"|(?P<selected>入[选選](?:[优優]良|典[范範]|特色){_TOPIC}\s*[:\uff1a]))"
    r"(?=$|[。!\uff01\s:\uff1a—-])",
)
_NOMINATOR_DECISION = re.compile(
    r"(?:^|[。!?\uff01\uff1f])\s*(?:[:*#]+\s*)?"
    r"(?:(?:我(?:就先|就|已|先|決定|决定)?)?\s*"
    r"(?P<withdrawn>撤回(?:本案|提名))"
    r"|我(?:就先|就|已|先|決定|决定)\s*(?P<passed>通[过過]了))"
    r"(?=$|[。!\uff01\s—-])",
)
_MEMBER_FIELDS = ("lead", "column1", "column2", "column3")


def _topic_title(value: str, board: Page, prefix: str) -> str | None:
    """Recognize a topic subpage reference.

    Returns:
        The local project topic title, or none for other destinations.
    """
    page = _local_page(value, board)
    if page is None:
        return None
    title = page.title(with_section=False)
    if not title.startswith(prefix):
        return None
    name = title.removeprefix(prefix)
    return title if name and name.split("/", 1)[0] not in _POTENTIAL else None


def _opening_prose(code: Wikicode, board: Page, prefix: str) -> str:
    """Read visible prose through the first reply.

    Returns:
        Opening text with direct topic transclusions treated as links.
    """
    nodes = []
    for node in _opening_body(code).nodes:
        if isinstance(node, Template):
            title = _topic_title(str(node.name), board, prefix)
            if title and not node.params:
                nodes.append(Text(f"[[{title}]]"))
                continue
        nodes.append(node)
    return _discussion_text(Wikicode(nodes))


def _kind(heading: str, opening: str) -> str | None:
    """Interpret the stated nomination or reassessment.

    Returns:
        The workflow key when the request identifies one action.
    """
    wording = heading + "\n" + opening
    if _REASSESSMENT.search(heading):
        return "ftrc"
    grades = [kind for kind, grade in _GRADES.items() if grade.search(heading)]
    if len(grades) == 1 and _PROMOTION.search(heading):
        return grades[0]
    if _REASSESSMENT.search(opening):
        return "ftrc"
    if _PROMOTION.search(wording) is None:
        return None
    if not grades:
        grades = [
            kind for kind, grade in _GRADES.items() if grade.search(opening)
        ]
    return grades[0] if len(grades) == 1 else None


def _opening(text: str) -> tuple[dt.datetime, str, Wikicode] | None:
    """Identify the first verifiable signature in the opening.

    Returns:
        The UTC instant, author, and signed prose, or none if unsigned.
    """
    offset = 0
    for line in text.splitlines(keepends=True):
        if (match := _SIGNATURE.search(line)) and not line[
            match.end() :
        ].strip():
            user = _signer(line[: match.start()])
            timestamp = _timestamp(match)
            if user is not None and timestamp is not None:
                prose = mwparserfromhell.parse(text[: offset + match.start()])
                for link in prose.filter_wikilinks():
                    if _signature_user(str(link)) is not None:
                        prose.remove(link)
                return dt.datetime.fromisoformat(timestamp), user, prose
        offset += len(line)
    return None


def _archived(code: Wikicode, board: Page) -> bool:
    """Identify archive wrappers around discussions.

    Returns:
        Whether an archive wrapper closes the section.
    """
    return any(
        (_name(node, board) or "").casefold() in _ARCHIVE_TEMPLATES
        for node in code.filter_templates(recursive=False)
    ) or any(
        node.has("class")
        and "mw-archivedtalk" in str(node.get("class").value).split()
        for node in code.filter_tags(recursive=False)
    )


def _closure(
    code: Wikicode, board: Page, nominator: str, started: dt.datetime
) -> tuple[dt.datetime | None, str | None]:
    """Find the outcome of a discussion and its closing signature.

    Returns:
        A verified closure time and outcome, an undated archive closure,
        or two unknown values for a discussion with no closing evidence.
    """
    text = _discussion_text(code)
    previous = 0
    for match in _SIGNATURE.finditer(text):
        comment = text[previous : match.start()]
        previous = match.end()
        user = _signer(comment.rsplit("\n", 1)[-1])
        stamp = _timestamp(match)
        if user is None or stamp is None:
            continue
        signed_at = dt.datetime.fromisoformat(stamp)
        if signed_at < started or (signed_at == started and user == nominator):
            continue
        words = mwparserfromhell.parse(comment).strip_code()
        decision = _DECISION.search(words)
        if decision is None and user == nominator:
            decision = _NOMINATOR_DECISION.search(words)
        if decision is not None:
            outcome = decision.lastgroup
            return signed_at, "passed" if outcome == "selected" else outcome
    return None, "ended" if _archived(code, board) else None


def _candidates(
    site: BaseSite,
    source: SourcePage,
    *,
    include_closed: bool,
) -> Iterator[tuple[str, AlertEvidence]]:
    """Read signed openings on the current project talk page.

    Yields:
        The topic title and observed discussion identity of each case.
    """
    board = Page(site, TOPIC_BOARD)
    revision = source.revision
    if source.redirect or source.title != board.title() or revision is None:
        return
    prefix = Page(site, _TOPIC_ROOT).title() + "/"
    for anchor, section in _sections(mwparserfromhell.parse(revision.text)):
        if not anchor or not isinstance(heading := section.nodes[0], Heading):
            continue
        if heading.level not in {2, 3}:
            continue
        signed = _opening(_opening_prose(section, board, prefix))
        if signed is None:
            continue
        started, nominator, opening = signed
        kind = _kind(heading.title.strip_code(), opening.strip_code())
        if not kind:
            continue
        closed_at, result = _closure(section, board, nominator, started)
        if result is not None and (not include_closed or closed_at is None):
            continue
        references = (
            *heading.title.filter_wikilinks(),
            *opening.filter_wikilinks(),
        )
        titles = {
            title
            for link in references
            if (title := _topic_title(str(link.title), board, prefix))
            is not None
        }
        if len(titles) == 1:
            yield (
                titles.pop(),
                AlertEvidence(
                    kind,
                    discussion_title=f"{source.title}#{anchor}",
                    discussion_kind="discussion",
                    section=anchor,
                    started_at=started,
                    nominator=nominator,
                    participant_count=len({
                        user for user, _ in _signed_comments(section)
                    }),
                    closed_at=closed_at,
                    result=result,
                ),
            )


def _members(site: BaseSite, source: SourcePage) -> set[str]:
    """Inspect a group's member box.

    Returns:
        A unique set of explicitly linked mainspace pages.
    """
    if source.redirect or source.revision is None:
        return set()
    page = Page(site, source.title)
    code = mwparserfromhell.parse(source.revision.text)
    boxes = [
        box
        for box in active_templates(code)
        if (_name(box, page) or "").casefold() == "featured topic box"
        and not any(
            isinstance(parent, Template)
            or (
                isinstance(parent, Tag)
                and str(parent.tag).casefold() == "noinclude"
            )
            for parent in code.get_ancestors(box)
        )
    ]
    if len(boxes) != 1:
        return set()
    params = _params(boxes[0])
    members = set()
    for field in _MEMBER_FIELDS:
        if field not in params:
            continue
        field_text = mwparserfromhell.parse(_discussion_text(params[field]))
        for link in field_text.filter_wikilinks():
            article = _local_page(str(link.title), page)
            if article is not None and article.namespace() == Namespace.MAIN:
                members.add(article.title(with_section=False))
    return members


def topic_candidates(
    site: BaseSite,
    source: SourcePage,
    *,
    include_closed: bool = False,
    facts: AlertMetadata | None = None,
) -> AlertRows:
    """Return each nominated group's proposals in source order."""
    if (
        source.revision is None
        or source.redirect
        or source.title != Page(site, TOPIC_BOARD).title()
    ):
        return {}

    def parse() -> AlertRows:
        """Return all distinct proposals grouped by topic."""
        evidence = defaultdict(list)
        for title, alert in _candidates(
            site, source, include_closed=include_closed
        ):
            evidence[title].append(alert)
        return {title: tuple(alerts) for title, alerts in evidence.items()}

    if facts is None:
        return parse()
    return facts.evidence(source.revision, f"topics:1:{include_closed}", parse)


def parse_topic_alerts(
    site: BaseSite,
    candidates: AlertRows,
    *,
    topic_sources: Mapping[str, SourcePage],
    project_titles: Collection[str],
    facts: AlertMetadata | None = None,
) -> AlertRows:
    """Match signed topic reviews to current project members.

    Args:
        site: Source wiki client for canonical local titles.
        candidates: Checked topic requests keyed by page title.
        topic_sources: Current topic subpages keyed by canonical title.
        project_titles: Current project subject titles.
        facts: Saved membership facts for checked topic subpages.

    Returns:
        Each applicable topic's distinct discussions, in source
        order. The topic title represents the entire nominated group.
    """
    matches = {}
    for title, alerts in candidates.items():
        page = topic_sources.get(title)
        if (
            page is None
            or page.title != title
            or page.redirect
            or page.revision is None
        ):
            continue
        members = (
            _members(site, page)
            if facts is None
            else facts.titles(
                page.revision, "members:1", partial(_members, site, page)
            )
        )
        if any(member in project_titles for member in members):
            matches[title] = alerts
    return matches
