"""Read Chinese Wikipedia maintenance tags and their associated topics.

The Merge family (94465333, 93723195, 91236098) uses explicit target
namespaces and passes archived deletion instructions to VfdLink or
VfdMergeFromLink. The Split family (77171957, 85411738, 71671495) uses
several distinct discussion parameters. RMCategory (73021815) tracks
active move requests after RM is substituted, and Requested move
(93001974) supplies the banner's timestamp and alternatives. Vfd
(70202894) selects the detailed deletion template, with VfdLink
(68896622) pointing to its discussion. Rfc (88694398),
Editprotected/main (95844741), Delete (89648764 and Module:Delete
90946561) and Copyvio (95432149) have separate workflows. See
https://zh.wikipedia.org/w/index.php?oldid=REVISION.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from dataclasses import dataclass, replace
from functools import cache
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote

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
from opencc import OpenCC
from pywikibot import Page
from pywikibot.exceptions import InvalidTitleError, SiteDefinitionError
from pywikibot.page import BaseLink
from pywikibot.site import Namespace

from shared.support.dates import parse_complete_date
from shared.support.templates import active_templates, template_page
from shared.support.wikitext import clean_value
from tasks.zhwiki.article_milestones import explicit_account
from tasks.zhwiki.reviews import (
    _SIGNATURE,
    _discussion_text,
    _section_anchors,
    _signature_user,
    _signed_comments,
    _timestamp,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Mapping

Direction = Literal["to", "from", "with"]
DiscussionKind = Literal["discussion", "talk"]

_MERGE_DIRECTIONS: dict[str, Direction] = {
    "merge": "with",
    "merge to": "to",
    "merge from": "from",
}
_TEMPLATES = {
    "merge": (
        "Merge",
        "Mergedisputed",
        "合併建議",
        "合并建议",
        "建議合併",
        "建议合并",
        "條目合併",
        "条目合并",
        "合併條目",
        "合并条目",
        "合併頁面",
        "合并页面",
        "頁面合併",
        "页面合并",
    ),
    "merge to": (
        "Merge to",
        "Mergeto",
        "合併至",
        "合并至",
        "合并到",
        "合併到",
    ),
    "merge from": (
        "Merge from",
        "Mergefrom",
        "Mergesection",
        "Mergesections",
        "合併自",
        "合并自",
        "合并從",
        "合併從",
        "合并从",
    ),
    "split": ("Split", "拆分", "分拆", "分割"),
    "split section": ("Split section", "Splitsection", "分割段落"),
    "split dab": ("Split dab",),
    "notability": ("Notability", "收錄標準", "收录标准"),
    "speedy": (
        "Delete",
        "D",
        "Db",
        "Db-reason",
        "Deletebecause",
        "速删",
        "Speedy",
        "SD",
        "快删",
        "CSD",
        "Csd",
        "DELETE",
        "QD",
        "速刪",
        "快刪",
    ),
    "copyvio": (
        "Copyvio",
        "侵权",
        "侵權",
        "侵犯版權",
        "侵犯版权",
        "Noncommercial",
        "Nonderivative",
    ),
    "requested move": (
        "Requested move",
        "Move",
        "Moveoptions",
        "Requestedmove",
        "Requestmove",
        "Move request",
        "Moverequest",
        "移動請求",
        "移动请求",
        "建议移动",
        "建議移動",
        "Reqm",
        "请求移动",
        "請求移動",
        "移动建议",
        "移動建議",
    ),
    "move": ("RMCategory", "移动请求分类", "移動請求分類"),
    "rfc": ("Rfc", "RfC", "Rfc subpage", "征求意见", "徵求意見"),
    "edit_request": (
        "Editprotected",
        "Editprotect",
        "Sudo",
        "EP",
        "Ep",
        "请求编辑",
        "請求編輯",
        "编辑请求",
        "編輯請求",
        "請求編輯受保護的頁面",
        "请求编辑受保护的页面",
        "Editsemiprotected",
        "FPER",
        "Fper",
        "Edit fully-protected",
        "SPER",
        "Edit semi-protected",
        "Edit protected",
    ),
    "vfd": ("Vfd", "VFD", "Xfd"),
    "afd": ("Afd", "AFD"),
    "cfd": ("Cfd",),
    "tfd": ("Tfd", "TfD"),
    "rfd": ("Rfd",),
    "ffd": ("Ifd", "Ffd"),
    "mfd": ("Mfd",),
}
_ALIASES = {
    alias: template
    for template, aliases in _TEMPLATES.items()
    for alias in aliases
}
_TEMPLATE_KINDS = {
    "merge to": "merge",
    "merge from": "merge",
    "split section": "split",
    "split dab": "split",
    "requested move": "move",
}
_MULTIPLE_ISSUES = {
    "Mi",
    "Multiple issues",
    "Multi issues",
    "Article issues",
    "Articleissues",
    "Issues",
    "多個問題",
    "多个问题",
    "數個問題",
    "数个问题",
    "問題條目",
    "问题条目",
}
_MERGE_OR_SPLIT = {"merge", "split"}
_TALK_REQUESTS = {"move", "rfc", "edit_request"}
_DELETION_TYPES = {"afd", "cfd", "tfd", "rfd", "ffd", "mfd"}
_VFD_MODES = {
    mode: kind
    for kind, modes in {
        "afd": ("a", "afd", "article", "talk", "條目", "条目"),
        "cfd": ("c", "cfd", "category", "category talk", "分类", "分類"),
        "tfd": ("t", "tfd", "template", "模板"),
        "rfd": ("r", "rfd", "redirect", "重定向"),
        "ffd": (
            "i",
            "ifd",
            "image",
            "media",
            "image talk",
            "file",
            "file talk",
            "圖像",
            "图像",
        ),
        "mfd": (
            "m",
            "mfd",
            "msic",
            "misc",
            "user talk",
            "wikipedia",
            "wikipedia talk",
            "help",
            "help talk",
            "portal",
            "portal talk",
            "draft",
            "draft talk",
            "template talk",
            "综合",
            "綜合",
            "module",
            "模块",
            "模塊",
            "模組",
            "module talk",
            "模块讨论",
            "模塊討論",
            "模組討論",
            "topic",
            "wikiproject",
            "维基专题",
            "維基專題",
            "wikiproject talk",
            "维基专题讨论",
            "維基專題討論",
        ),
    }.items()
    for mode in modes
}
_CATEGORY_NAMESPACES = {Namespace.CATEGORY, Namespace.CATEGORY_TALK}
_FILE_NAMESPACES = {Namespace.FILE, Namespace.FILE_TALK}
_MODULE_NAMESPACE = 828
_PENDING_MOVE = {"", "h", "need move", "nm"}
_DATE_TEXT = re.compile(
    r"[0-9]{4}\s*(?:年\s*[0-9]{1,2}月\s*[0-9]{1,2}日|"
    r"[-/][0-9]{1,2}[-/][0-9]{1,2})",
)
_YEAR_MONTH = re.compile(r"([0-9]{4})(?:\s*年\s*|-)([0-9]{1,2})月?")
_MONTH_YEAR = re.compile(r"([0-9]{1,2})\s*月\s*([0-9]{4})")
_LIST_MARKUP = {"*", "#", ":"}
_SPEEDY_CODE = re.compile(r"[a-z][0-9]{1,2}", re.IGNORECASE)
_TOPIC_WORDS = {
    "merge": re.compile(
        r"合[併并]|併[入進]|并入|merg(?:e|ing)", re.IGNORECASE
    ),
    "split": re.compile(r"拆[分開开]|分[拆割離离]|split", re.IGNORECASE),
}
_MAX_TARGETS = 20
_MAX_REASON = 500
_RFC_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_COPYVIO_BOARD = "Wikipedia:頁面存廢討論/疑似侵權"


@dataclass(frozen=True, slots=True)
class AlertEvidence:
    """An active tag or independently matched discussion observation."""

    kind: str
    direction: Direction | None = None
    targets: tuple[str, ...] = ()
    discussion_title: str | None = None
    section: str | None = None
    started_at: dt.datetime | None = None
    started_on: str | None = None
    nominator: str | None = None
    reason: str | None = None
    discussion_kind: DiscussionKind | None = None
    topic_id: str | None = None
    participant_count: int | None = None
    closed_at: dt.datetime | None = None
    result: str | None = None

    @property
    def identity(
        self,
    ) -> tuple[str, Direction | None, tuple[str, ...], str | None]:
        """Tag identity independent of mutable details."""
        return (
            self.kind,
            self.direction,
            tuple(sorted(self.targets)),
            self.topic_id or self.section,
        )


def _local_page(value: str, context: Page) -> Page | None:
    """Normalize an explicit target without loading source content.

    Returns:
        A local page identity or none if the value is unusable.
    """
    value = value.lstrip(": ").strip()
    if not value or value.startswith("//") or "://" in value:
        return None
    if value.startswith("#"):
        value = context.title(with_section=False) + value
    try:
        page = Page(context.site, value)
        if page.site == context.site and page.namespace() >= 0:
            return page
    except InvalidTitleError, SiteDefinitionError, ValueError:
        pass
    return None


def _linked_page(value: Wikicode | None, context: Page) -> Page | None:
    """Resolve a literal title or a single wikilink.

    Returns:
        The local destination, with its section when specified.
    """
    if value is None:
        return None
    nodes = [
        node
        for node in value.nodes
        if not isinstance(node, Comment)
        and not (isinstance(node, Text) and not str(node).strip())
    ]
    match nodes:
        case [Wikilink() as link]:
            return _local_page(str(link.title), context)
        case _:
            if value.filter_wikilinks() or value.filter_templates():
                return None
            return _local_page(clean_value(value) or "", context)


def _name(template: Template, context: Page) -> str | None:
    """Resolve a template call according to the site's title rules.

    Returns:
        Its namespace-free title with MediaWiki's original case rules.
    """
    name = template_page(template.name, context.site)
    if name is None or name.namespace() != Namespace.TEMPLATE:
        return None
    if name.site != context.site:
        return None
    return name.title(with_ns=False)


def _params(template: Template) -> dict[str, Wikicode]:
    """Read a template's case-sensitive parameters.

    Returns:
        Literal key/value pairs with the last occurrence of each key.
    """
    return {str(param.name).strip(): param.value for param in template.params}


def _text(params: Mapping[str, Wikicode], key: str) -> str | None:
    """Read one parameter as plain text.

    Returns:
        A bounded value or none when no text is present.
    """
    if value := clean_value(params.get(key)):
        return value[:_MAX_REASON].rstrip()
    return None


def _date(value: str) -> tuple[dt.datetime | None, str | None]:
    """Recognize recorded calendar precision.

    Returns:
        Either an exact UTC instant or an ISO day or month, if present.
    """
    try:
        instant = dt.datetime.fromisoformat(value)
        if instant.tzinfo is not None:
            return instant.astimezone(dt.UTC), None
    except OverflowError, ValueError:
        pass
    if _DATE_TEXT.fullmatch(value):
        day = parse_complete_date(value)
        return None, day.isoformat() if day is not None else None
    month = _YEAR_MONTH.fullmatch(value)
    if month is not None:
        year, number = month.groups()
    elif month := _MONTH_YEAR.fullmatch(value):
        number, year = month.groups()
    else:
        return None, None
    try:
        day = dt.date(int(year), int(number), 1)
    except ValueError:
        return None, None
    return None, f"{day.year:04d}-{day.month:02d}"


def _opening_signature(text: str) -> tuple[dt.datetime | None, str | None]:
    """Read signature evidence before any indented response.

    Returns:
        The opening UTC instant and the identifiable signer, if any.
    """
    for line in text.splitlines():
        if (found := _SIGNATURE.search(line)) and not line[
            found.end() :
        ].strip():
            timestamp = _timestamp(found)
            if timestamp is not None:
                return (
                    dt.datetime.fromisoformat(timestamp),
                    _signer(line[: found.start()]),
                )
    return None, None


def _signer(prefix: str) -> str | None:
    """Check that the author link belongs to the signature.

    Returns:
        The nearest signature account, if no prose separates it from
        the timestamp. A bare timestamp has no identified signer.
    """
    for link in reversed(mwparserfromhell.parse(prefix).filter_wikilinks()):
        author = _signature_user(str(link))
        if author is not None:
            tail = prefix.rpartition(str(link))[2]
            return None if any(c.isalnum() for c in tail) else author
    return None


def _opening_body(content: Wikicode) -> Wikicode:
    """Isolate the opening before the first indented answer or subtopic.

    Returns:
        The section's leading nodes with reply markup excluded.
    """
    for index, node in enumerate(content.nodes):
        if not isinstance(node, Tag) or node.wiki_markup not in _LIST_MARKUP:
            continue
        after = content.nodes[index + 1 : index + 2]
        nested = (
            after
            and isinstance(after[0], Tag)
            and (after[0].wiki_markup in _LIST_MARKUP)
        )
        if nested or node.wiki_markup == ":":
            return Wikicode(content.nodes[:index])
    return content


def _target_titles(
    params: Mapping[str, Wikicode],
    page: Page,
    limit: int = _MAX_TARGETS,
) -> tuple[str, ...]:
    """Read numbered parameters as local titles.

    Returns:
        Distinct targets in the order used by the banner.
    """
    return tuple(
        dict.fromkeys(
            target.title()
            for number in range(1, limit + 1)
            if (target := _linked_page(params.get(str(number)), page))
            is not None
        )
    )


def _talk_title(page: Page) -> str | None:
    """Find the discussion page for a local title.

    Returns:
        The paired talk title when supported by its namespace.
    """
    talk = page if page.isTalkPage() else page.toggleTalkPage()
    return talk.title(with_section=False) if talk is not None else None


def _merge_discussion(
    page: Page,
    alert: AlertEvidence,
    params: Mapping[str, Wikicode],
) -> str | None:
    """Apply the discussion rules of the Merge family.

    Returns:
        The banner's local talk, explicit discussion or deletion log.
    """
    if alert.direction != "with" and alert.reason:
        date = (
            alert.started_at.date().isoformat()
            if alert.started_at
            else (alert.started_on or "")
        )
        if day := parse_complete_date(date):
            section = (
                alert.targets[0]
                if alert.direction == "from" and (alert.targets)
                else page.title(with_section=False)
            )
            return f"Wikipedia:頁面存廢討論/記錄/{day:%Y/%m/%d}#{section}"
        return None
    if "discuss" in params:
        discussion = _linked_page(params["discuss"], page)
        return discussion.title() if discussion is not None else None
    if alert.direction == "from" or not alert.targets or page.isTalkPage():
        return _talk_title(page)
    target = _local_page(alert.targets[0], page)
    if target is not None:
        # Use the marked page's talk namespace with the first target's
        # title without its namespace.
        title = target.title(with_ns=False, with_section=False)
        return Page(BaseLink(title, page.namespace() + 1, page.site)).title()
    return None


def _merge_or_split(
    alert: AlertEvidence,
    template: str,
    page: Page,
    params: Mapping[str, Wikicode],
) -> AlertEvidence:
    """Apply the rules of the Merge and Split families.

    Returns:
        The tag's targets, direction and discussion link.
    """
    limit = 1 if template == "split section" else _MAX_TARGETS
    alert = replace(alert, targets=_target_titles(params, page, limit))
    if alert.kind == "merge":
        direction = _MERGE_DIRECTIONS[template]
        alert = replace(alert, direction=direction)
        return _with_discussion(alert, _merge_discussion(page, alert, params))
    parameter = "talk" if template == "split section" else "discuss"
    discussion = _linked_page(params.get(parameter), page)
    title = discussion.title() if discussion is not None else _talk_title(page)
    return _with_discussion(replace(alert, direction="to"), title)


def _with_discussion(
    alert: AlertEvidence,
    title: str | None,
) -> AlertEvidence:
    """Record a local discussion link at its observed precision.

    Returns:
        Evidence with a discussion page or section target.
    """
    kind: DiscussionKind | None = None
    if title:
        kind = "discussion" if title.partition("#")[2] else "talk"
    return replace(alert, discussion_title=title, discussion_kind=kind)


def _move_targets(
    params: Mapping[str, Wikicode],
    page: Page,
) -> tuple[str, ...]:
    """Read title alternatives from the subject move banner.

    Returns:
        Up to four title proposals.
    """
    fields = {
        str(number): params[key]
        for number, choices in enumerate(
            (
                ("1", "proposal", "proposal1"),
                ("2", "proposal2"),
                ("3", "proposal3"),
                ("4", "proposal4"),
            ),
            1,
        )
        if (key := next((key for key in choices if key in params), ""))
    }
    return _target_titles(fields, page, 4)


def _move_request(
    alert: AlertEvidence,
    page: Page,
    params: Mapping[str, Wikicode],
    subject: Page | None = None,
) -> AlertEvidence | None:
    """Match an active RMCategory request to its subject.

    Returns:
        Evidence with the move title, if this request is applicable.
    """
    if (
        (_text(params, "3") or "").casefold() not in _PENDING_MOVE
        or _text(params, "ok")
        or _text(params, "no")
    ):
        return None
    if subject is None and page.isTalkPage():
        subject = page.toggleTalkPage()
    original = _linked_page(params.get("1"), page)
    if (
        original is None
        or subject is None
        or (_subject_key(original.title()) != _subject_key(subject.title()))
    ):
        return None
    target = _linked_page(params.get("2"), page)
    return replace(
        alert,
        direction="to",
        targets=(target.title(),) if target else (),
    )


def _simple_tag(
    alert: AlertEvidence,
    template: str,
    page: Page,
    params: Mapping[str, Wikicode],
) -> AlertEvidence | None:
    """Read the remaining workflow-specific fields.

    Returns:
        Evidence from an active tag of the supplied template type.
    """
    match template:
        case "requested move":
            discussion = _linked_page(params.get("talk"), page)
            alert = _with_discussion(
                replace(
                    alert, direction="to", targets=_move_targets(params, page)
                ),
                discussion.title()
                if discussion is not None
                else _talk_title(page),
            )
        case "move":
            return _move_request(alert, page, params)
        case "rfc":
            alert = replace(alert, topic_id=_text(params, "rfcid"))
        case "edit_request":
            return None if _closed_edit_request(params) else alert
        case "speedy":
            reasons = []
            for key, value in params.items():
                if (
                    key.isascii()
                    and key.isdecimal()
                    and (reason := clean_value(value))
                ):
                    reasons.append(
                        reason.upper()
                        if _SPEEDY_CODE.fullmatch(reason)
                        else reason
                    )
            reason = ", ".join(reasons)[:_MAX_REASON] or alert.reason
            bot = explicit_account(_text(params, "bot") or "")
            alert = replace(alert, reason=reason, nominator=bot)
        case "copyvio":
            sign = _discussion_text(params.get("sign", Wikicode([])))
            instant, user = _opening_signature(sign)
            date = _text(params, "date") or ""
            anchor = (
                date if re.fullmatch(r"[0-9]{1,2}月[0-9]{1,2}日", date) else ""
            )
            alert = _with_discussion(
                replace(
                    alert,
                    started_at=instant or alert.started_at,
                    started_on=None if instant else alert.started_on,
                    nominator=user,
                    reason=_text(params, "url"),
                ),
                f"{_COPYVIO_BOARD}#{anchor}" if anchor else _COPYVIO_BOARD,
            )
    return alert


def _closed_edit_request(params: Mapping[str, Wikicode]) -> bool:
    """Check the flags accepted by Template:Editprotected/main.

    Returns:
        Whether the request was accepted or refused.
    """
    ok, no = (_text(params, key) for key in ("ok", "no"))
    if "ok" not in params:
        ok = _text(params, "OK")
    if "no" not in params:
        no = _text(params, "NO")
    return bool(ok or no or (_text(params, "1") or "").upper() in {"OK", "NO"})


def _vfd_kind(
    page: Page,
    params: Mapping[str, Wikicode],
    kinds: Collection[str],
) -> str | None:
    """Apply Template:Vfd's mode and namespace rules.

    Returns:
        The explicit mode or the local namespace's default. On a file
        page the default needs the already observed deletion category.
    """
    if mode := _text(params, "2"):
        return _VFD_MODES.get(mode.casefold())
    namespace = page.namespace()
    if namespace in _FILE_NAMESPACES:
        observed = {"ffd", "mfd"}.intersection(kinds)
        return next(iter(observed)) if len(observed) == 1 else None
    if namespace in _CATEGORY_NAMESPACES:
        return "cfd"
    if namespace == Namespace.TEMPLATE:
        return "tfd"
    if namespace in {Namespace.MAIN, Namespace.TALK}:
        return "afd"
    return _VFD_MODES.get(str(page.site.namespace(namespace)).casefold())


def _deletion_tag(
    alert: AlertEvidence,
    page: Page,
    params: Mapping[str, Wikicode],
    *,
    generic: bool,
) -> AlertEvidence | None:
    """Read a deletion banner independently of its central discussion.

    Returns:
        Its recorded date, reason and corresponding log when available.
    """
    kind = alert.kind
    force = _text(params, "2" if generic else "force")
    if (
        kind == "tfd"
        and page.namespace() not in {Namespace.TEMPLATE, _MODULE_NAMESPACE}
        and not force
    ):
        return None
    if kind == "cfd" and page.namespace() not in _CATEGORY_NAMESPACES:
        return None
    value = _text(params, "date")
    if "date" not in params and (generic or kind == "afd"):
        value = _text(params, "time")
    instant, day = _date(value or "")
    if instant is not None:
        day = instant.date().isoformat()
    title = None
    if day and (parsed := parse_complete_date(day)) is not None:
        board = "檔案存廢討論" if kind == "ffd" else "頁面存廢討論"
        subject = page.title(with_section=False)
        title = f"Wikipedia:{board}/記錄/{parsed:%Y/%m/%d}#{subject}"
    return _with_discussion(
        replace(
            alert,
            started_at=instant,
            started_on=None if instant else day,
            reason=_text(params, "1"),
        ),
        title,
    )


def _tag(
    template: str,
    node: Template,
    page: Page,
    section: str | None,
    kinds: Collection[str],
) -> AlertEvidence | None:
    """Read dates and details from the selected tag.

    Returns:
        The active mark and its available evidence.
    """
    params = _params(node)
    generic = template == "vfd"
    kind = (
        _vfd_kind(page, params, kinds)
        if generic
        else _TEMPLATE_KINDS.get(template, template)
    )
    if kind is None or kind not in kinds:
        return None
    if kind in _DELETION_TYPES:
        return _deletion_tag(
            AlertEvidence(kind, section=section), page, params, generic=generic
        )
    if (kind == "merge" or template == "requested move") and (
        _text(params, "categories") == "no"
    ):
        return None
    time = _text(params, "time") or ""
    date = _text(params, "date") or ""
    if template == "requested move" and not time:
        years = (_text(params, key) or "" for key in ("year", "month", "day"))
        time = "-".join(years)
    instant, day = (None, None)
    if kind in _MERGE_OR_SPLIT or template in {"requested move", "notability"}:
        instant, day = _date(time if template != "split dab" else "")
        if instant is None and day is None and kind != "move":
            instant, day = _date(date)
    alert = AlertEvidence(
        kind,
        section=section,
        started_at=instant,
        started_on=day,
        reason=_text(params, "reason"),
    )
    if kind in _MERGE_OR_SPLIT:
        return _merge_or_split(alert, template, page, params)
    return _simple_tag(alert, template, page, params)


def _sections(code: Wikicode) -> Iterator[tuple[str | None, Wikicode]]:
    """Yield the lead and each topic's direct body and exact anchor."""
    for heading in code.filter_headings(recursive=False):
        heading.title = mwparserfromhell.parse(str(heading.title))
    anchors = _section_anchors(code)
    for section in code.get_sections(flat=True):
        first = section.nodes[0] if section.nodes else None
        anchor = anchors[id(first)] if isinstance(first, Heading) else None
        yield anchor or None, section


def _parse_source(text: str) -> Wikicode:
    """Read the source structure around Chinese language variants.

    Variant switches can balance apostrophe markup only after expansion.
    A style tag spanning intervening headings would hide their anchors.

    Returns:
        Parsed wikitext with apostrophe markup retained as literal text.
    """
    return mwparserfromhell.parse(text, skip_style_tags=True)


def parse_alerts(
    page: Page,
    text: str,
    kinds: Collection[str] | str,
) -> tuple[AlertEvidence, ...]:
    """Read current tags or compare the same tag in historical wikitext.

    Args:
        page: The exact local page carrying the source text.
        text: Wikitext of one known revision.
        kinds: Maintenance workflows applicable to this source.

    Returns:
        Current direct tag evidence in source order. Multiple source
        sections are retained. Copied examples contribute no evidence.
    """
    kinds = (kinds,) if isinstance(kinds, str) else kinds
    evidence = []
    for anchor, section in _sections(_parse_source(text)):
        for node in active_templates(section):
            name = _name(node, page)
            template = _ALIASES.get(name or "")
            if template is None:
                continue
            if (
                template in _TALK_REQUESTS
                and not page.isTalkPage()
                and not (
                    template == "rfc" and page.namespace() == Namespace.PROJECT
                )
            ):
                continue
            if any(
                isinstance(parent, Template)
                and _name(parent, page) not in _MULTIPLE_ISSUES
                for parent in section.get_ancestors(node)
            ):
                continue
            alert = _tag(template, node, page, anchor, kinds)
            if alert is None:
                continue
            if template in _TALK_REQUESTS:
                marker = node if template in {"rfc", "edit_request"} else None
                alert = _topic_evidence(alert, page, anchor, section, marker)
            evidence.append(alert)
    rfc_id_counts = Counter(
        row.topic_id for row in evidence if row.kind == "rfc"
    )
    return tuple(
        _with_discussion(
            row, f"{page.title(with_section=False)}#rfc_{row.topic_id}"
        )
        if row.topic_id
        and rfc_id_counts[row.topic_id] == 1
        and _RFC_ID.fullmatch(row.topic_id)
        else row
        for row in evidence
    )


def _topic_evidence(
    alert: AlertEvidence,
    page: Page,
    anchor: str | None,
    section: Wikicode,
    marker: Template | None = None,
) -> AlertEvidence:
    """Read an opening from a matched topic.

    Returns:
        Its verified signature and section link, if present.
    """
    start = next(
        (i + 1 for i, node in enumerate(section.nodes) if node is marker),
        0,
    )
    content = Wikicode(section.nodes[start:])
    opening = _discussion_text(_opening_body(content))
    instant, nominator = _opening_signature(opening)
    title = page.title(with_section=False)
    return _with_discussion(
        replace(
            alert,
            started_at=instant,
            started_on=None,
            nominator=nominator,
            participant_count=len({
                user for user, _ in _signed_comments(content)
            })
            or None,
        ),
        f"{title}#{anchor}" if anchor else title,
    )


def _topic_link_matches(
    alert: AlertEvidence,
    page: Page,
    anchor: str | None,
) -> bool:
    """Check a banner's explicit discussion link.

    Returns:
        Whether the source links to this section or its archive parent.
    """
    title, _, fragment = (alert.discussion_title or "").partition("#")
    if not title or not fragment or anchor is None:
        return False
    candidate = page.title(with_section=False)
    return (
        candidate == title or candidate.startswith(title + "/")
    ) and unquote(fragment).replace(" ", "_") == anchor


def _mentions(code: Wikicode, page: Page) -> set[str]:
    """Normalize subject links outside quoted source.

    Returns:
        Comparison keys for local destinations without fragments.
    """
    return {
        _subject_key(target.title(with_section=False))
        for link in mwparserfromhell.parse(
            _discussion_text(code)
        ).filter_wikilinks()
        if (target := _local_page(str(link.title), page)) is not None
    }


@cache
def _simplifier() -> OpenCC:
    """Load Chinese script matching rules on first use.

    Returns:
        The cached Simplified Chinese converter.
    """
    return OpenCC("t2s")


def _subject_key(title: str) -> str:
    """Prepare a title only for script-aware comparison.

    Returns:
        A Simplified Chinese comparison key with spaces.
    """
    return _simplifier().convert(title.replace("_", " "))


def _matching_merge_or_split(
    alert: AlertEvidence,
    subject: Page,
    page: Page,
    section: Wikicode,
) -> bool:
    """Match a named merge or split topic to the marked pages.

    Returns:
        Whether the topic refers to the requested change and titles.
    """
    heading = section.nodes[0] if section.nodes else None
    if not isinstance(heading, Heading):
        return False
    text = heading.title.strip_code()
    if _TOPIC_WORDS[alert.kind].search(text) is None:
        return False
    mentions = _mentions(heading.title, page) | _mentions(section, page)
    title = _subject_key(subject.title(with_section=False))
    talk = _talk_title(subject)
    local = page.title(with_section=False) == talk
    simplified_heading = _subject_key(text)
    if not local and title not in mentions and title not in simplified_heading:
        return False
    if (
        page.isTalkPage()
        and (counterpart := page.toggleTalkPage()) is not None
    ):
        mentions.add(_subject_key(counterpart.title(with_section=False)))
    targets = {
        _subject_key(target.partition("#")[0]) for target in alert.targets
    }
    return not targets or any(
        target in mentions or target in simplified_heading
        for target in targets
    )


def _matching_move(
    alert: AlertEvidence,
    subject: Page,
    page: Page,
    section: Wikicode,
) -> bool:
    """Compare a move banner with the substituted RMCategory request.

    Returns:
        Whether the active marker identifies the subject and a proposed
        title appearing on the subject banner, when it names one.
    """
    targets = {_subject_key(title) for title in alert.targets}
    for marker in active_templates(section):
        if _ALIASES.get(_name(marker, page) or "") != "move":
            continue
        match = _move_request(alert, page, _params(marker), subject)
        if match is None:
            continue
        if not targets or any(
            _subject_key(title) in targets for title in match.targets
        ):
            return True
    return False


def _related_topic_only(
    subject: Page,
    page: Page,
    section: Wikicode,
) -> bool:
    """Keep related discussions linked to a proposal's own opening.

    Returns:
        Whether a linked topic introduces the subject in its replies.
    """
    talk = _subject_key(_talk_title(subject) or "")
    candidate = _subject_key(page.title(with_section=False))
    if candidate == talk or candidate.startswith(talk + "/"):
        return False
    title = _subject_key(subject.title(with_section=False))
    heading = section.nodes[0] if section.nodes else None
    mentions = _mentions(_opening_body(section), page)
    if isinstance(heading, Heading):
        mentions |= _mentions(heading.title, page)
    return title not in mentions


def match_alert_discussion(
    alert: AlertEvidence,
    subject: Page,
    discussion_page: Page,
    text: str,
) -> AlertEvidence | None:
    """Find unambiguous local or explicitly linked opening evidence.

    An exact current chapter link takes precedence. Inferred merge and
    split matches must identify the workflow and the marked subjects.
    A topic on an archive cannot supply a current date by heading alone.

    Returns:
        The matched discussion evidence, or none for missing or
        conflicting candidates.
    """
    topics = tuple(_sections(_parse_source(text)))
    matches = [
        (anchor, section)
        for anchor, section in topics
        if _topic_link_matches(alert, discussion_page, anchor)
    ]
    explicit = bool(matches)
    predicate = None
    if alert.kind in _MERGE_OR_SPLIT:
        predicate = _matching_merge_or_split
    elif alert.kind == "move":
        predicate = _matching_move
    if not matches and predicate is not None:
        matches = [
            (anchor, section)
            for anchor, section in topics
            if predicate(alert, subject, discussion_page, section)
        ]
    if len(matches) != 1:
        return None
    anchor, section = matches[0]
    topic = _topic_evidence(alert, discussion_page, anchor, section)
    if alert.kind in _MERGE_OR_SPLIT:
        later = (
            alert.started_at is not None
            and topic.started_at is not None
            and topic.started_at > alert.started_at
        )
        if later or (
            not explicit
            and _related_topic_only(subject, discussion_page, section)
        ):
            # A later conversation may discuss an existing proposal.
            return replace(topic, started_at=None, nominator=None)
    return topic
