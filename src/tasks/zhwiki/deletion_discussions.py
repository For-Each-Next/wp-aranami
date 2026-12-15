"""Read nominations and decisions from Chinese Wikipedia deletion logs.

The filing and closure conventions are documented at
https://zh.wikipedia.org/wiki/Wikipedia:頁面存廢討論 and
https://zh.wikipedia.org/wiki/Wikipedia:檔案存廢討論.
Checked against individual nominations (95891226), shared batch
openings and relist notices (95894133), and the October 24 file log.
The November 19 page log puts signed decisions below horizontal rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from operator import attrgetter
from typing import TYPE_CHECKING
from urllib.parse import quote

import mwparserfromhell
from mwparserfromhell.nodes import (
    Comment,
    Heading,
    Tag,
    Template,
    Text,
    Wikilink,
)
from mwparserfromhell.wikicode import Wikicode
from pywikibot import Link, Page
from pywikibot.exceptions import InvalidTitleError, SiteDefinitionError

from data.alert_metadata import DeletionDiscussion
from shared.review_sources import FILE_LOG_PREFIX, LOG_PREFIX
from tasks.zhwiki.reviews import (
    _QUOTED_TAGS,
    _SIGNATURE,
    _section_anchors,
    _signature_user,
    _timestamp,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from pywikibot.site import BaseSite

    from data.alert_metadata import AlertMetadata
    from shared.sources.revisions import RevisionContent
    from shared.sources.wiki import SourcePage

_LOG_TITLE = re.compile(
    rf"(?:{re.escape(LOG_PREFIX)}|{re.escape(FILE_LOG_PREFIX)})"
    r"[0-9]{4}/[0-9]{2}/[0-9]{2}",
)
_BATCH_HEADING = re.compile(r"批量|仍掛有|仍挂有")
_OPENING_LABEL = re.compile(
    r"(?:提交|提[報报]|提[刪删])"
    r"(?:[^\n:\uff1a]{0,40}的[維维]基人及[時时][間间]|[人者]及[時时][間间])"
    r"\s*[:\uff1a]",
)
_INDENT = re.compile(r"(?:^|\n)[ \t]*[:*#;]+[ \t]*")
_DELETE = r"(?:(?:快速|[傾倾]向)?[刪删]除)"
_KEEP = r"(?:(?:快速|[傾倾]向|[暫暂][時时])?保留)"
_OTHER = (
    r"中立|重定向|合[併并]|移[動动](?:到(?:用[戶户][頁页]|草稿))?|"
    r"[刪删][後后]重建|到[時时]重建|改[為为]消歧[義义]|"
    r"不留重定向移[動动]|[遷迁]移到(?:[詞词]典|[語语][錄录]|"
    r"文[庫库]|教科[書书]|[導导][遊游]|[學学]院)"
)
_TEMPLATE_POSITION = re.compile(
    rf"(?P<delete>{_DELETE}|vd|vsd)|(?P<keep>{_KEEP}|vk|vsk|vtk)|"
    rf"(?P<other>{_OTHER}|vm|vmp|vmove|vmerge|vsrm|撤回|withdrawn?)",
)
_TEMPLATE_MARKER = re.compile(r"\{\{(delete|keep|other)\}\}")
_PLAIN_POSITION = re.compile(
    rf"^\s*(?:[\uff08(][\u00d7○\uff1d±►◇][\uff09)]\s*)?"
    rf"(?:(?P<delete>{_DELETE})|(?P<keep>{_KEEP})|(?P<other>{_OTHER}))"
    r"\s*[:\uff1a]",
)
_UNSIGNED_REASON = re.compile(r"\{\{(?:delete|keep|other)\}\}\s*理[據据]")
_QUOTED_OR_OPPOSED = re.compile(
    r"(?:[「『“\"]|反[對对]|不同意|不支持|不[贊赞]成|不建[議议]|"
    r"不[應应]|不是)\s*$",
)
_LIST_MARKUP = {"*", ":", "#", ";"}
_CLOSURE_TEMPLATES = {"delh", "talkendh"}
_CLOSURE_FOOTERS = {"delf", "talkendf"}
_RESULTS = {
    "d": "deleted",
    "delete": "deleted",
    "deleted": "deleted",
    "k": "kept",
    "keep": "kept",
    "kept": "kept",
    "merge": "merged",
    "merged": "merged",
    "r": "redirected",
    "redirect": "redirected",
    "redirected": "redirected",
    "withdrawn": "withdrawn",
    "no consensus": "no_consensus",
    "move": "moved",
    "moved": "moved",
}
_RESULT_WORDS = {
    "deleted": r"(?:快速)?[刪删]除",
    "kept": r"(?:快速|[暫暂][時时])?保留",
    "merged": r"合[併并]|[併并]入",
    "redirected": r"重定向",
    "withdrawn": r"撤回",
    "no_consensus": r"[無无]共[識识]|未[達达]成共[識识]",
    "moved": r"移[動动]",
}
_CLOSING_WORD = re.compile(
    r"^[\s:*#]*(?:[結结]案(?:[結结]果)?\s*[:\uff1a]\s*)?(?:"
    + "|".join(
        f"(?P<{result}>{words})" for result, words in _RESULT_WORDS.items()
    )
    + r")(?=$|[\s.\uff0c\u3002\uff1a\uff1b:;,]|[到至為为])"
)
_EXCLUDED_TAGS = _QUOTED_TAGS | {"s", "del", "strike"}


@dataclass(frozen=True, slots=True)
class _SignedComment:
    """Identify a signature and its statement's positions."""

    user: str
    timestamp: str
    positions: frozenset[str]
    labelled_opening: bool


def _template_name(node: Template) -> str:
    """Normalize a local template name.

    Returns:
        The template's unprefixed case-folded title.
    """
    name = str(node.name).strip().replace("_", " ").casefold()
    prefix, _, title = name.partition(":")
    return title.strip() if prefix in {"template", "模板"} else name


def _relist_notice(node: Tag) -> bool:
    """Return whether a visible tag contains a substituted relist."""
    return node.has("class") and (
        "xfd_relist" in str(node.get("class").value).split()
    )


def _relisted(code: Wikicode) -> bool:
    """Check the current round for explicit, unquoted relist notices.

    Returns:
        Whether a relist template or its substituted markup is visible.
    """
    for node in code.nodes:
        if isinstance(node, Template) and _template_name(node) == "relist":
            return True
        if (
            isinstance(node, Tag)
            and str(node.tag).strip().casefold() not in _EXCLUDED_TAGS
            and (_relist_notice(node) or _relisted(node.contents))
        ):
            return True
    return False


def _comment_tag(node: Tag) -> str:
    """Read a visible HTML tag in one written comment.

    Returns:
        Its comment text with structural breaks and indentation.
    """
    tag = str(node.tag).strip().casefold()
    if tag in _EXCLUDED_TAGS or _relist_notice(node):
        return ""
    if tag in {"br", "hr"}:
        return "\n"
    markup = node.wiki_markup if node.wiki_markup in _LIST_MARKUP else ""
    return markup + _comment_text(node.contents)


def _comment_text(code: Wikicode) -> str:
    """Keep visible signatures and explicit opinion markers.

    Returns:
        Comment text with recognized opinion templates normalized.
    """
    parts = []
    for node in code.nodes:
        if isinstance(node, Text | Wikilink):
            parts.append(str(node))
        elif isinstance(node, Template):
            position = _TEMPLATE_POSITION.fullmatch(_template_name(node))
            if position and position.lastgroup:
                parts.append("{{" + position.lastgroup + "}}")
        elif isinstance(node, Tag):
            parts.append(_comment_tag(node))
        elif isinstance(node, Heading):
            parts.append("\n")
    return "".join(parts)


def _comments(text: str) -> Iterator[_SignedComment]:
    """Read signed statements in source order.

    Yields:
        Signatures paired with any associated disposition markers.
    """
    previous = 0
    for stamp in _SIGNATURE.finditer(text):
        prefix = text[previous : stamp.start()]
        previous = stamp.end()
        user = _signature_user(prefix)
        timestamp = _timestamp(stamp)
        if user is None or timestamp is None:
            continue
        statement = _INDENT.split(prefix)[-1]
        positions = {
            position[1]
            for position in _TEMPLATE_MARKER.finditer(statement)
            if not _QUOTED_OR_OPPOSED.search(statement[: position.start()])
        }
        plain = _PLAIN_POSITION.match(statement)
        if plain and plain.lastgroup:
            positions.add(plain.lastgroup)
        yield _SignedComment(
            user,
            timestamp,
            frozenset(positions),
            bool(_OPENING_LABEL.search(statement)),
        )


def _opening(
    text: str,
    comments: list[_SignedComment],
) -> _SignedComment | None:
    """Identify the signed submission.

    Returns:
        A unique labelled signature or an unlabelled signed opening.
    """
    labelled = [comment for comment in comments if comment.labelled_opening]
    if labelled or _OPENING_LABEL.search(text):
        return labelled[0] if len(labelled) == 1 else None
    stamp = _SIGNATURE.search(text)
    if not comments or stamp is None:
        return None
    prefix = text[: stamp.start()]
    earlier = _INDENT.split(prefix)[:-1]
    if any(_UNSIGNED_REASON.search(part) for part in earlier):
        return None
    first = comments[0]
    return (
        first
        if first.user == _signature_user(prefix)
        and first.timestamp == _timestamp(stamp)
        else None
    )


def _subject_titles(
    site: BaseSite,
    heading: Heading,
    *,
    plain: bool = False,
) -> tuple[str, ...]:
    """Normalize explicit subjects in a nomination heading.

    Returns:
        Local titles at the links' own destinations, in heading order.
    """
    links = heading.title.filter_wikilinks(recursive=False)
    if links and any(
        not isinstance(node, Wikilink | Comment)
        and str(node).strip(" \t\n、\uff0c,")
        for node in heading.title.nodes
    ):
        return ()
    targets = [str(link.title) for link in links]
    if not targets and plain:
        targets.append(heading.title.strip_code().strip())
    result = []
    for target in targets:
        try:
            link = Link(target, source=site)
            if link.site == site and link.section is None:
                result.append(link.canonical_title())
        except InvalidTitleError, SiteDefinitionError, ValueError:
            continue
    return tuple(dict.fromkeys(result))


def _batch_footer(body: Wikicode) -> tuple[Wikicode, Wikicode]:
    """Find the batch byline below the final child.

    Returns:
        Child-specific text and the shared block after its separator.
    """
    for index in range(len(body.nodes) - 1, -1, -1):
        node = body.nodes[index]
        if isinstance(node, Tag) and node.wiki_markup == "----":
            footer = Wikicode(body.nodes[index + 1 :])
            if _OPENING_LABEL.search(_comment_text(footer)):
                return Wikicode(body.nodes[:index]), footer
    return body, Wikicode([])


def _cases(
    site: BaseSite,
    code: Wikicode,
) -> Iterator[tuple[Heading, tuple[str, ...], Wikicode, Wikicode]]:
    """Read individual sections and children in batch nominations.

    Yields:
        A heading, its explicit subjects, and local and shared text.
    """
    for section in code.get_sections(levels=[2], include_lead=False):
        heading = section.nodes[0]
        body = Wikicode(section.nodes[1:])
        direct = _subject_titles(site, heading)
        if direct:
            yield heading, direct, body, Wikicode([])
            continue
        lead, *children = body.get_sections(levels=[3], include_lead=True)
        if children:
            bodies = [Wikicode(child.nodes[1:]) for child in children]
            bodies[-1], footer = _batch_footer(bodies[-1])
            shared = Wikicode([*lead.nodes, *footer.nodes])
            batch = _BATCH_HEADING.search(
                str(heading.title),
            ) or _OPENING_LABEL.search(_comment_text(shared))
            if batch:
                for child, local in zip(children, bodies, strict=True):
                    child_heading = child.nodes[0]
                    subjects = _subject_titles(site, child_heading, plain=True)
                    yield child_heading, subjects, local, shared
                continue
        subjects = _subject_titles(site, heading, plain=True)
        yield heading, subjects, body, Wikicode([])


def _closure(
    code: Wikicode,
) -> tuple[Wikicode, str | None, str | None]:
    """Separate a signed disposition from the enclosed discussion.

    Returns:
        Discussion text, explicit result and signed decision time.
        An ambiguous or unsigned decision leaves its time unknown.
    """
    result = None
    separator = None
    for index, node in enumerate(code.nodes):
        if isinstance(node, Heading):
            break
        if isinstance(node, Template):
            name = _template_name(node)
            if name in _CLOSURE_TEMPLATES and result is None:
                value = (
                    str(node.get("1").value).strip() if node.has("1") else ""
                )
                word = _CLOSING_WORD.match(value)
                result = _RESULTS.get(value.casefold()) or (
                    word.lastgroup if word else "ended"
                )
            elif name in _CLOSURE_FOOTERS and result is not None:
                if separator is None:
                    break
                decision = _comment_text(
                    Wikicode(code.nodes[separator + 1 : index]),
                )
                signed = list(_comments(decision))
                word = _CLOSING_WORD.match(decision)
                if len(signed) == 1 and word and word.lastgroup:
                    return (
                        Wikicode(code.nodes[:separator]),
                        word.lastgroup,
                        signed[0].timestamp,
                    )
                break
        elif (
            result is not None
            and isinstance(node, Tag)
            and str(node.tag).strip().casefold() == "hr"
        ):
            separator = index
    return code, result, None


def _evidence(
    local: Wikicode,
    shared: Wikicode,
    *,
    discussion_url: str,
    source_url: str,
    revision_id: int,
) -> DeletionDiscussion:
    """Count signed respondents and their latest explicit positions.

    Returns:
        The observed opening and participation in the matched section.
    """
    shared_text = _comment_text(shared)
    local_text = _comment_text(local)
    shared_comments = list(_comments(shared_text))
    local_comments = list(_comments(local_text))
    opening = _opening(shared_text, shared_comments) or _opening(
        local_text,
        local_comments,
    )
    if opening is None:
        return DeletionDiscussion(discussion_url, source_url, revision_id)
    respondents: dict[str, frozenset[str]] = {}
    for comment in sorted(
        [*shared_comments, *local_comments],
        key=attrgetter("timestamp"),
    ):
        if (
            comment.user != opening.user
            and comment.timestamp >= opening.timestamp
            and (comment.positions or comment.user not in respondents)
        ):
            respondents[comment.user] = comment.positions
    return DeletionDiscussion(
        discussion_url=discussion_url,
        source_url=source_url,
        source_revision_id=revision_id,
        started_at=opening.timestamp,
        nominator=opening.user,
        participant_count=len(respondents),
        delete_count=sum(
            stance == {"delete"} for stance in respondents.values()
        ),
        keep_count=sum(stance == {"keep"} for stance in respondents.values()),
    )


def _case_evidence(
    local: Wikicode,
    shared: Wikicode,
    *,
    discussion_url: str,
    source_url: str,
    revision: RevisionContent,
) -> DeletionDiscussion:
    """Read the opening, replies, and disposition of a matched case.

    Returns:
        Evidence pinned to the exact log revision and section.
    """
    local, local_result, local_end = _closure(local)
    shared, shared_result, shared_end = _closure(shared)
    evidence = _evidence(
        local,
        shared,
        discussion_url=discussion_url,
        source_url=source_url,
        revision_id=revision.revision_id,
    )
    result = local_result or shared_result
    end = local_end if local_result else shared_end
    if end and (
        (evidence.started_at and end < evidence.started_at)
        or end > revision.timestamp.isoformat(timespec="seconds")
    ):
        end = None
    return replace(
        evidence,
        result=result,
        closed_at=end,
        relisted=_relisted(local) or _relisted(shared),
    )


def inspect_deletion_log(
    site: BaseSite,
    source: SourcePage,
    *,
    titles: Collection[str],
) -> tuple[dict[str, tuple[DeletionDiscussion, ...]], frozenset[str]]:
    """Match current daily-log nominations to canonical project titles.

    Args:
        site: Chinese Wikipedia client used for title and URL rules.
        source: Current revision of a page or file deletion log.
        titles: Canonical project titles, including namespaces.

    Returns:
        Open sections by subject in source order and subjects with an
        explicit closure on this log. Distinct rounds keep their own
        anchors. Unknown openings leave response counts unknown.
    """
    current, closed = observe_deletion_log(site, source, titles=titles)
    return current, frozenset(closed)


def observe_deletion_log(
    site: BaseSite,
    source: SourcePage,
    *,
    titles: Collection[str],
    facts: AlertMetadata | None = None,
) -> tuple[
    dict[str, tuple[DeletionDiscussion, ...]],
    dict[str, tuple[DeletionDiscussion, ...]],
]:
    """Match daily-log sections to known project subjects.

    Returns:
        Active and closed discussions in log order, keyed by title.
    """
    revision = source.revision
    if (
        revision is None
        or source.redirect
        or not titles
        or _LOG_TITLE.fullmatch(source.title) is None
    ):
        return {}, {}

    def parse() -> Iterator[tuple[str, DeletionDiscussion]]:
        """Yield facts for every subject on the active log."""
        yield from _read_log(site, source.title, revision)

    entries = parse() if facts is None else facts.discussions(revision, parse)
    current: dict[str, list[DeletionDiscussion]] = {}
    closed: dict[str, list[DeletionDiscussion]] = {}
    for title, evidence in entries:
        if title not in titles:
            continue
        fragment = not evidence.discussion_url.endswith("#")
        if evidence.result is not None or fragment:
            bucket = closed if evidence.result else current
            bucket.setdefault(title, []).extend(
                (evidence,) if fragment else ()
            )
    return (
        {title: tuple(discussions) for title, discussions in current.items()},
        {title: tuple(discussions) for title, discussions in closed.items()},
    )


def _read_log(
    site: BaseSite,
    title: str,
    revision: RevisionContent,
) -> Iterator[tuple[str, DeletionDiscussion]]:
    """Yield revision facts before project selection."""
    code = mwparserfromhell.parse(revision.text)
    for heading in code.filter_headings(recursive=False):
        for link in heading.title.filter_wikilinks():
            if link.text is None and str(link.title).strip().startswith(":"):
                # The link's leading colon escapes the namespace action.
                # MediaWiki omits it from the heading and anchor.
                link.text = str(link.title).strip().removeprefix(":").lstrip()
    anchors = _section_anchors(code)
    source_page = Page(site, title)
    discussion_url = source_page.full_url()
    source_url = source_page.permalink(
        oldid=revision.revision_id,
        with_protocol=True,
    )
    for heading, subjects, local, shared in _cases(site, code):
        if not subjects:
            continue
        fragment = quote(anchors[id(heading)], safe="")
        evidence = _case_evidence(
            local,
            shared,
            discussion_url=f"{discussion_url}#{fragment}",
            source_url=f"{source_url}#{fragment}",
            revision=revision,
        )
        for subject in subjects:
            yield subject, evidence
