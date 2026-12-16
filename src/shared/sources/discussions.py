"""Read rendered comment bodies from pinned wiki revisions.

DiscussionTools supplies each comment's rendered HTML separately, with
signatures excluded. Preserve local language choices for the read-only
conversion pass without transcluding the original wikitext again.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from html import escape
from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import unquote

from shared.review_sources import DISCUSSION_TEXT_LIMIT, DISCUSSION_VARIANTS
from shared.sources.language_conversion import decode_conversion
from shared.support.activity import report_activity

if TYPE_CHECKING:
    from pywikibot.site import BaseSite

DISCUSSION_BATCH_SIZE = 50
_PREFIX = "aranami-discussion-"
_MANUAL = re.compile(r"-\{([^{}]*)\}-")
_ZH_FALLBACK = ("zh", "zh-hans", "zh-hant", *DISCUSSION_VARIANTS[1:])
_MARKUP = {ord(char): f"&#{ord(char)};" for char in "[]{}|_:~"}
_USER_LINK = re.compile(
    r"(?:user|用户|用戶|使用者):([^<>#[\]{}|/?]+)", re.IGNORECASE
)
_PING_NAMES = frozenset({"ping", "reply to", "replyto", "回复", "回覆"})
_MAX_HTML_BYTES = 8 * 1024 * 1024
_MAX_ITEMS = 10_000
_MAX_DEPTH = 256
_MAX_ID_BYTES = 4096
_MAX_ACCOUNT_BYTES = 1000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_VOID = frozenset({
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
})
_OMIT = frozenset({
    "annotation",
    "annotation-xml",
    "audio",
    "figure",
    "gallery",
    "iframe",
    "img",
    "noscript",
    "script",
    "style",
    "video",
})
_BLOCK = frozenset({
    "blockquote",
    "br",
    "dd",
    "div",
    "dl",
    "dt",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "li",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
})
_OMIT_CLASSES = frozenset({
    "reference",
    "references",
    "mw-editsection",
    "mw-ref",
    "mw-reflink-text",
    "mw-file-element",
    "mw-file-description",
})


@dataclass(frozen=True)
class RenderedComment:
    """Carry one rendered comment and its immutable source identity."""

    revision_id: int
    comment_id: str
    author: str
    timestamp: str
    text: str


def _literal(text: str) -> str:
    """Encode wiki syntax.

    Returns:
        Inert wikitext with the convertible words still visible.
    """
    return escape(text).translate(_MARKUP)


def _local_rule(body: str, *, render: bool) -> str:
    """Preserve local choices and strip page-wide conversion effects.

    Returns:
        A parser-safe rule, or the default label when working offline.
    """
    flags, bar, value = body.partition("|")
    if not bar:
        flags, value = "", body
    if flags.strip().upper() in {"H", "T", "-"}:
        return ""
    languages = [code.strip() for code in flags.split(";")]
    if all(code in _ZH_FALLBACK for code in languages):
        if not render:
            return value
        return "-{" + ";".join(languages) + "|" + _literal(value) + "}-"
    choices = {}
    for pair in value.split(";"):
        key, separator, label = pair.partition(":")
        lang = key.strip().lower()
        if separator and lang in _ZH_FALLBACK and label.strip():
            choices[lang] = label.strip()
    if choices and flags.strip().upper() != "R":
        if not render:
            return next(
                choices[lang] for lang in _ZH_FALLBACK if lang in choices
            )
        rule = ";".join(
            f"{lang}:{_literal(label)}" for lang, label in choices.items()
        )
        return "-{" + rule + ";}-"
    return "-{R|" + _literal(value) + "}-" if render else value


def fallback_discussion_text(text: str) -> str:
    """Recover the default Chinese label without a network request.

    Returns:
        Plain text with local choices resolved, or no usable text.
    """
    plain = _MANUAL.sub(
        lambda match: _local_rule(match[1], render=False), text
    )
    return _normalize(plain.replace("-{", "").replace("}-", ""))


def _normalize(text: str) -> str:
    """Normalize whitespace in otherwise visible discussion text.

    Returns:
        A single line without ASCII control characters.
    """
    return " ".join(_CONTROL.sub(" ", text).split())


def _conversion_text(text: str) -> str:
    """Encode all visible prose except reconstructed local rules.

    Returns:
        One safe text item for a read-only MediaWiki parse request.
    """
    parts = []
    start = 0
    for match in _MANUAL.finditer(text):
        parts.extend((
            _literal(text[start : match.start()]),
            _local_rule(match[1], render=True),
        ))
        start = match.end()
    parts.append(_literal(text[start:]))
    return "".join(parts)


def convert_discussion_texts(
    site: BaseSite, texts: tuple[str, ...], *, variant: str
) -> tuple[str, ...]:
    """Convert a batch of pinned discussion titles or rendered comments.

    Args:
        site: Read-only source wiki client.
        texts: Visible text with optional local conversion choices.
        variant: Requested Chinese language variant.

    Returns:
        One plain text label per input in the original order.

    Raises:
        ValueError: The request or the response is incomplete or unsafe.
    """
    if (
        variant not in DISCUSSION_VARIANTS
        or not 1 <= len(texts) <= DISCUSSION_BATCH_SIZE
        or any(
            not isinstance(text, str)
            or not text.strip()
            or len(text) > DISCUSSION_TEXT_LIMIT
            or _CONTROL.search(text)
            for text in texts
        )
    ):
        message = "Invalid discussion conversion batch."
        raise ValueError(message)
    markup = "\n".join(
        f'<span id="{_PREFIX}{index}">{_conversion_text(text)}</span>'
        for index, text in enumerate(texts)
    )
    report_activity(
        "mediawiki",
        "discussion_conversion",
        wiki=site.dbName(),
        target=f"{len(texts)} texts ({variant})",
    )
    response = site.simple_request(
        action="parse",
        title="Aranami discussion conversion",
        text=markup,
        # Resolve local choices here instead of producing Parsoid nodes.
        parser="legacy",
        contentmodel="wikitext",
        variant=variant,
        prop="text",
        disablelimitreport=True,
        disableeditsection=True,
        formatversion=2,
    ).submit()
    parsed = (
        response.get("parse")
        if isinstance(response, dict) and "error" not in response
        else None
    )
    html = parsed.get("text") if isinstance(parsed, dict) else None
    labels = decode_conversion(html, len(texts), prefix=_PREFIX)
    if any(_CONTROL.search(text) for text in labels):
        message = "Converted discussion text contains control characters."
        raise ValueError(message)
    result = tuple(fallback_discussion_text(text) for text in labels)
    if any(not text or len(text) > DISCUSSION_TEXT_LIMIT for text in result):
        message = "Invalid converted discussion text."
        raise ValueError(message)
    return result


def _metadata(raw: str | None) -> dict:
    """Decode optional Parsoid metadata.

    Returns:
        An object or an empty mapping for damaged attributes.
    """
    if not raw or len(raw) > _MAX_HTML_BYTES:
        return {}
    try:
        data = json.loads(raw)
    except ValueError, RecursionError:
        return {}
    return data if isinstance(data, dict) else {}


def _fragment(rule: object) -> str:
    """Read one non-recursive Parsoid HTML fragment.

    Returns:
        Visible text after applying the comment visibility filters.
    """
    raw = rule.get("t") if isinstance(rule, dict) else None
    if isinstance(raw, dict):
        raw = raw.get("_h")
    if not isinstance(raw, str):
        return ""
    return _visible_text(raw, variants=False)


def _variant_label(raw: str | None) -> str:
    """Retain visible choices from empty language conversion elements.

    Returns:
        A local choice for later parsing, or no replacement text.
    """
    data = _metadata(raw)
    literal = _fragment(data.get("disabled"))
    if literal:
        return "-{" + literal + "}-"
    partial = data.get("filter")
    if isinstance(partial, dict) and (text := _fragment(partial)):
        codes = partial.get("l")
        if isinstance(codes, list) and all(
            code in _ZH_FALLBACK for code in codes
        ):
            return "-{" + ";".join(codes) + "|" + text + "}-"
    choices = data.get("twoway", data.get("bidir"))
    if not isinstance(choices, list):
        return ""
    pairs = [
        f"{rule['l']}:{label}"
        for rule in choices
        if isinstance(rule, dict)
        and rule.get("l") in _ZH_FALLBACK
        and (label := _fragment(rule))
    ]
    return "-{" + ";".join(pairs) + ";}-" if pairs else ""


def _account(title: str) -> str:
    """Recognize a plain username in a local user page title.

    Returns:
        Account label without exposing arbitrary link data.
    """
    match = _USER_LINK.fullmatch(title.replace("_", " "))
    if not match or not _public_text(match[1], _MAX_ACCOUNT_BYTES):
        return ""
    name = match[1].strip()
    # Keep a Chinese username unchanged in all rendered variants.
    return name if name.isascii() else "-{" + name + "}-"


def _ping(raw: str | None) -> str:
    """Recover arguments only from a single known Ping transclusion.

    Returns:
        A plain mention if its rendered text is missing the user link.
    """
    parts = _metadata(raw).get("parts")
    if not isinstance(parts, list) or len(parts) != 1:
        return ""
    part = parts[0]
    template = part.get("template") if isinstance(part, dict) else None
    if not isinstance(template, dict):
        return ""
    target, params = template.get("target"), template.get("params")
    name = target.get("wt") if isinstance(target, dict) else None
    if (
        not isinstance(name, str)
        or name.replace("_", " ").strip().casefold() not in _PING_NAMES
        or not isinstance(params, dict)
    ):
        return ""
    users = [
        username
        for key, param in params.items()
        if key.isdecimal()
        and isinstance(param, dict)
        and isinstance(value := param.get("wt"), str)
        and (username := _account("User:" + value))
    ]
    return "@" + "、".join(users) if users else ""


def _missing_label(tag: str, values: dict[str, str | None]) -> str:
    """Look up an empty link or mention in the pinned render.

    Returns:
        A user label when the rendered target identifies the account.
    """
    if tag == "a":
        href = (values.get("href") or "").partition("#")[0].partition("?")[0]
        if href.startswith(("./", "/wiki/")):
            title = unquote(href.removeprefix("./").removeprefix("/wiki/"))
            return _account(title)
        if not href or href == "/w/index.php":
            return _account(values.get("title") or "")
    if "mw:Transclusion" in (values.get("typeof") or "").split():
        return _ping(values.get("data-mw"))
    return ""


class _VisibleText(HTMLParser):
    """Keep visible body text without media or hidden markup."""

    def __init__(self, *, variants: bool) -> None:
        """Prepare a detached HTML fragment parser."""
        super().__init__(convert_charrefs=True)
        self._variants = variants
        self._stack: list[tuple[str, bool, int, str | int]] = []
        self._external_number = 0
        self._parts: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """Track hidden/media ancestry and visible block separators.

        Raises:
            ValueError: The HTML ancestry exceeds its depth bound.
        """
        values = dict(attrs)
        classes = set((values.get("class") or "").split())
        style = re.sub(r"\s+", "", values.get("style") or "").casefold()
        blocked = (
            bool(self._stack and self._stack[-1][1])
            or tag in _OMIT
            or bool(classes & _OMIT_CLASSES)
            or "hidden" in values
            or (values.get("aria-hidden") or "").casefold() == "true"
            or "display:none" in style
            or "visibility:hidden" in style
            or "mw:File" in (values.get("typeof") or "")
        )
        if not blocked and tag in _BLOCK:
            self._parts.append(" ")
        if tag not in _VOID:
            if len(self._stack) >= _MAX_DEPTH:
                message = "Rendered comment HTML exceeds its depth bound."
                raise ValueError(message)
            if (
                not blocked
                and self._variants
                and tag in {"span", "div"}
                and (label := _variant_label(values.get("data-mw-variant")))
            ):
                self._parts.append(label)
                blocked = True
            fallback: str | int
            if blocked:
                fallback = ""
            elif tag == "a" and {"external", "autonumber"} <= classes:
                # Parsoid leaves numbering to the browser's CSS.
                self._external_number += 1
                fallback = self._external_number
            else:
                fallback = _missing_label(tag, values)
            self._stack.append((tag, blocked, len(self._parts), fallback))

    def handle_startendtag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        """Handle self-closing elements without retaining ancestry."""
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        """Close matching ancestry and separate visible blocks."""
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index][0] == tag:
                _, blocked, start, fallback = self._stack[index]
                del self._stack[index:]
                if fallback:
                    self._restore_label(start, fallback)
                if not blocked and tag in _BLOCK:
                    self._parts.append(" ")
                break

    def _restore_label(self, start: int, fallback: str | int) -> None:
        """Recover CSS link numbers and missing mentions."""
        visible = _normalize("".join(self._parts[start:]))
        if isinstance(fallback, int):
            if not visible:
                self._parts[start:] = [f"[{fallback}]"]
        elif not visible or visible in {"@", "@\uff1a", "@:"}:
            if start and self._parts[start - 1].endswith("@"):
                fallback = fallback.removeprefix("@")
            elif visible.startswith("@") and not fallback.startswith("@"):
                fallback = "@" + fallback
            self._parts[start:] = [fallback + visible.removeprefix("@")]
        elif fallback.startswith("-{") and visible == fallback[2:-2]:
            self._parts[start:] = [fallback]

    def handle_data(self, data: str) -> None:
        """Retain decoded text only from visible nodes."""
        if not self._stack or not self._stack[-1][1]:
            self._parts.append(data)

    def text(self) -> str:
        """Return rendered visible text with normalized whitespace.

        Returns:
            Link labels and expanded template text without HTML markup.
        """
        return _normalize("".join(self._parts))


def _visible_text(html: str, *, variants: bool = True) -> str:
    """Convert one already rendered comment body to plain visible text.

    Returns:
        Visible text, preserving inline labels without exposing markup.
    """
    parser = _VisibleText(variants=variants)
    parser.feed(html)
    parser.close()
    return parser.text()


def _public_text(value: object, limit: int) -> bool:
    """Check a bounded printable source identity.

    Returns:
        Whether a nonempty string stays within its encoded byte limit.
    """
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value.encode()) <= limit
        and _CONTROL.search(value) is None
    )


def _comment(item: dict, revision_id: int) -> RenderedComment:
    """Validate one comment identity and its rendered body.

    Returns:
        Exact comment metadata with UTC signature time and visible text.

    Raises:
        ValueError: Identity, timestamp or rendered HTML is malformed.
    """
    identity, author, stamp, html = (
        item.get("id"),
        item.get("author"),
        item.get("timestamp"),
        item.get("html"),
    )
    if (
        not _public_text(identity, _MAX_ID_BYTES)
        or not identity.startswith("c-")
        or not _public_text(author, _MAX_ACCOUNT_BYTES)
        or not _public_text(stamp, 64)
        or not isinstance(html, str)
    ):
        message = "Rendered comment identity or body is malformed."
        raise ValueError(message)
    instant = dt.datetime.fromisoformat(stamp)
    if instant.utcoffset() != dt.timedelta() or instant.microsecond:
        message = "Rendered comment timestamp is not an exact UTC second."
        raise ValueError(message)
    return RenderedComment(
        revision_id,
        identity,
        author,
        instant.isoformat(timespec="seconds"),
        _visible_text(html),
    )


def read_comments(
    site: BaseSite,
    revision_id: int,
) -> tuple[RenderedComment, ...]:
    """Read signature-free rendered comments at one immutable revision.

    The DiscussionTools API renders the requested oldid with Parsoid and
    returns a separate HTML body per comment. Its `excludesignatures`
    flag removes signature content before plain-text conversion.
    Verified against ApiDiscussionToolsPageInfo.php on 9 November 2026:
    https://github.com/wikimedia/mediawiki-extensions-DiscussionTools

    Args:
        site: Existing read-only wiki client.
        revision_id: Positive source revision selected by the caller.

    Returns:
        Rendered bodies and verified comment identities. A valid empty
        discussion returns an empty tuple. Repeated identical comments
        are collapsed; conflicting observations remain unknown.

    Raises:
        ValueError: Revision identity, response, or bounds are invalid.
        TypeError: A response contains malformed structural fields.
    """
    if type(revision_id) is not int or revision_id <= 0:
        message = "Rendered comments require an explicit source revision."
        raise ValueError(message)
    report_activity(
        "mediawiki",
        "discussion_comments",
        wiki=site.dbName(),
        references=[("revision", revision_id)],
    )
    # Pywikibot has no high-level API for these revision-pinned bodies.
    response = site.simple_request(
        action="discussiontoolspageinfo",
        oldid=revision_id,
        prop="threaditemshtml",
        threaditemsflags="excludesignatures",
        formatversion=2,
    ).submit()
    try:
        threads = _thread_list(response, revision_id)
        return _decode_threads(threads, revision_id)
    except (TypeError, ValueError) as error:
        error.add_note(f"DiscussionTools source revision: {revision_id}.")
        raise


def _thread_list(response: object, revision_id: int) -> list[dict]:
    """Validate a revision-pinned thread envelope.

    Returns:
        The complete source thread list.

    Raises:
        ValueError: The API failed or reports a different revision.
        TypeError: The response omits its structured thread list.
    """
    result = (
        response.get("discussiontoolspageinfo")
        if isinstance(response, dict)
        else None
    )
    if (
        not isinstance(response, dict)
        or "error" in response
        or not isinstance(result, dict)
    ):
        message = "Rendered discussion source returned no complete result."
        raise ValueError(message)
    for envelope in (response, result):
        if any(
            type(envelope[key]) is not int or envelope[key] != revision_id
            for key in ("revid", "oldid")
            if key in envelope
        ):
            message = "Rendered discussion source revision does not match."
            raise ValueError(message)
    threads = result.get("threaditemshtml")
    if not isinstance(threads, list):
        message = "Rendered discussion source has no thread list."
        raise TypeError(message)
    return threads


def _decode_threads(
    threads: list[dict],
    revision_id: int,
) -> tuple[RenderedComment, ...]:
    """Validate bounded thread items and collect their rendered bodies.

    Returns:
        Comment bodies with immutable revision and signature identities.
        Tree and flat-list repetitions are collapsed. Conflicting IDs
        are omitted without discarding independently verified comments.

    Raises:
        ValueError: Item identity, body, depth or size violates a bound.
        TypeError: A reply list is malformed.
    """
    stack = [(item, 0) for item in threads]
    comments = []
    seen = {}
    ambiguous = set()
    nodes = 0
    total = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if (
            not isinstance(item, dict)
            or nodes > _MAX_ITEMS
            or depth > _MAX_DEPTH
        ):
            message = "Rendered discussion source exceeds its item bounds."
            raise ValueError(message)
        html = item.get("html")
        if html is not None:
            if not isinstance(html, str):
                message = "Rendered thread HTML is malformed."
                raise ValueError(message)
            total += len(html.encode())
            if total > _MAX_HTML_BYTES:
                message = "Rendered discussion HTML exceeds its byte bound."
                raise ValueError(message)
        if item.get("type") == "comment" or str(item.get("id", "")).startswith(
            "c-",
        ):
            comment = _comment(item, revision_id)
            previous = seen.get(comment.comment_id)
            if previous is None:
                seen[comment.comment_id] = comment
                comments.append(comment)
            elif previous != comment:
                ambiguous.add(comment.comment_id)
        replies = item.get("replies", [])
        if not isinstance(replies, list):
            message = "Rendered thread replies are malformed."
            raise TypeError(message)
        stack.extend((reply, depth + 1) for reply in reversed(replies))
    return tuple(
        comment for comment in comments if comment.comment_id not in ambiguous
    )
