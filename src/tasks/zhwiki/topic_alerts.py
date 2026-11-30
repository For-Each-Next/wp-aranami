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
from typing import TYPE_CHECKING

import mwparserfromhell
from mwparserfromhell.nodes import Heading, Tag, Template, Text
from mwparserfromhell.wikicode import Wikicode
from pywikibot import Page
from pywikibot.site import Namespace

from shared.config import PROJECT_TALK_PAGES
from shared.support.templates import active_templates
from tasks.zhwiki.alert_evidence import (
    AlertEvidence,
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
_OUTCOME = (
    r"通[过過](?:了)?|(?:未|不)通[过過]|入[选選]|"
    r"[结結]束|[关關][闭閉]|[结結]案|撤回|撤[销銷消]|除名|保留"
)
_DECISION = re.compile(
    rf"(?:^|[。!?\uff01\uff1f])\s*(?:[:*#]+\s*)?"
    rf"(?:(?:[结結][果论論案]|[总總][结結])\s*[:\uff1a]\s*(?:{_OUTCOME})"
    rf"|(?:本(?:次提名|案|{_TOPIC})|此案)?\s*已(?:{_OUTCOME})"
    rf"|入[选選](?:[优優]良|典[范範]|特色){_TOPIC}\s*[:\uff1a])"
    r"(?=$|[。!\uff01\s:\uff1a—-])",
)
_NOMINATOR_DECISION = re.compile(
    r"我(?:就|已|先|決定|决定).{0,16}(?:通[过過]了|撤回(?:本案|提名))"
    r"|(?:^|[。!?\uff01\uff1f])\s*(?:我)?撤回(?:本案|提名)"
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


def _closed(code: Wikicode, board: Page, nominator: str) -> bool:
    """Find evidence that the discussion concluded.

    Returns:
        Whether the section has an archive wrapper or signed outcome.
    """
    if any(
        (_name(node, board) or "").casefold() in _ARCHIVE_TEMPLATES
        for node in code.filter_templates(recursive=False)
    ) or any(
        node.has("class")
        and "mw-archivedtalk" in str(node.get("class").value).split()
        for node in code.filter_tags(recursive=False)
    ):
        return True
    text = _discussion_text(code)
    previous = 0
    for match in _SIGNATURE.finditer(text):
        comment = text[previous : match.start()]
        previous = match.end()
        user = _signer(comment.rsplit("\n", 1)[-1])
        if user is None or _timestamp(match) is None:
            continue
        words = mwparserfromhell.parse(comment).strip_code()
        if _DECISION.search(words) or (
            user == nominator and _NOMINATOR_DECISION.search(words)
        ):
            return True
    return False


def _candidates(
    site: BaseSite,
    source: SourcePage,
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
        if not kind or _closed(section, board, nominator):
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


def topic_candidate_titles(
    site: BaseSite,
    source: SourcePage,
) -> tuple[str, ...]:
    """Find topic subpages cited in live discussions.

    Returns:
        Distinct group titles in nomination order.
    """
    return tuple(
        dict.fromkeys(title for title, _ in _candidates(site, source))
    )


def parse_topic_alerts(
    site: BaseSite,
    source: SourcePage,
    *,
    topic_sources: Mapping[str, SourcePage],
    project_titles: Collection[str],
) -> dict[str, tuple[AlertEvidence, ...]]:
    """Match open topic reviews to current project members.

    Args:
        site: Source wiki client for canonical local titles.
        source: The Video games WikiProject talk revision.
        topic_sources: Current topic subpages keyed by canonical title.
        project_titles: Current project subject titles.

    Returns:
        Each applicable topic's distinct live discussions, in source
        order. The topic title represents the entire nominated group.
    """
    matching = {
        title
        for title, page in topic_sources.items()
        if page.title == title
        and not _members(site, page).isdisjoint(project_titles)
    }
    evidence = defaultdict(list)
    for title, alert in _candidates(site, source):
        if title in matching:
            evidence[title].append(alert)
    return {title: tuple(alerts) for title, alerts in evidence.items()}
