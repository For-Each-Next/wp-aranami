"""Extract local article prose from visible wikitext structures."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

import mwparserfromhell
from mwparserfromhell.definitions import is_visible
from mwparserfromhell.nodes import (
    ExternalLink,
    Heading,
    HTMLEntity,
    Tag,
    Template,
    Text,
    Wikilink,
)

from shared.support.wikitext import (
    COMMENT_RE,
    REF_RE,
    SELF_CLOSING_REF_RE,
    TAG_RE,
)
from shared.support.words import count_chinese_units

if TYPE_CHECKING:
    from mwparserfromhell.wikicode import Wikicode

type Mode = Literal["paragraph", "entry", "label"]

_PARAMETER_SEPARATORS = re.compile(r"[_ -]+")
_TEMPLATE_SPACES = re.compile(r"[_\s]+")
_TEMPLATE_NAMESPACES = {"template", "模板", "模版", "樣板", "样板"}
_NON_PROSE_LINKS = {
    "category",
    "分类",
    "分類",
    "file",
    "image",
    "檔案",
    "文件",
    "档案",
    "圖像",
    "图像",
}
_HIDDEN_TAGS = {
    "gallery",
    "math",
    "nowiki",
    "pre",
    "ref",
    "references",
    "source",
    "syntaxhighlight",
}
_HIDDEN_CLASSES = {
    "ambox",
    "gallery",
    "hatnote",
    "infobox",
    "metadata",
    "navbox",
    "reflist",
    "sidebar",
    "thumb",
    "toc",
}
_HIDDEN_STYLE = re.compile(r"(?:^|;)\s*display\s*:\s*none\b", re.IGNORECASE)
_WIKI_LIST = frozenset({"*", "#", ";", ":"})
_SENTENCE_END = re.compile(
    r"[。\uff01\uff1f]|[.!?](?=$|[\s\"'”\u2019\uff09)」』】])"
)
_MIN_ENTRY_UNITS = 8
_ABBREVIATION = re.compile(
    r"\b(?:inc|ltd|corp|co|jr|sr|mr|mrs|ms|dr|vs|no)\.(?=\W|$)",
    re.IGNORECASE,
)
_EMPHASIS = re.compile(r"'{2,}")
_FIELD_LABEL = re.compile(
    r"^\s*(?:(?:[開开][發发]商|[發发]行商|[發发]行日期|[發发]售日期|"
    r"[遊游][戲戏]平台|平台|[類类]型|[別别]名|配音|[聲声]優|"
    r"developers?|publishers?|release dates?|platforms?|genres?|"
    r"voiced by|voice actors?|alternate titles?)\s*[:\uff1a]|"
    r"(?:日文|英文|中文|原文|[簡简]体中文|繁[體体]中文)"
    r"(?:[標标][題题]|名[稱称]|名)\s*(?:[:\uff1a]|[為为]|是))",
    re.IGNORECASE,
)
_INLINE_FIELDS = {
    "abbr": "1",
    "ill": "1",
    "ja": "1",
    "lang": "2",
    "langx": "2",
    "lang-ja": "1",
    "lang-en": "1",
    "nihongo": "1",
    "nowrap": "1",
    "transl": "2",
}
_CLEANUP = (
    (COMMENT_RE, " "),
    (REF_RE, " "),
    (SELF_CLOSING_REF_RE, " "),
    (TAG_RE, " "),
    (re.compile(r"__[A-Z][A-Z_]*__"), " "),
    (_EMPHASIS, ""),
    (re.compile(r"\[\[|\]\]|\{\{|\}\}|[|!*#;:]"), " "),
    (re.compile(r"\s+"), " "),
)


@dataclass(frozen=True, slots=True)
class ProseProfile:
    """Configure the source fields that can supply prose.

    Attributes:
        non_prose_headings: Headings that begin the excluded tail.
        prose_templates: Templates with identified prose fields.
        prose_parameters: Full pattern for normalized prose field names.
        structured_templates: Template names and the exact fields shown
            as structured text. An asterisk covers positional fields.
    """

    non_prose_headings: frozenset[str] = frozenset()
    prose_templates: frozenset[str] = frozenset()
    prose_parameters: re.Pattern[str] | None = None
    structured_templates: tuple[tuple[str, tuple[str, ...]], ...] = ()


def _template_name(value: object) -> str:
    """Normalize a local template key without expanding its content.

    Returns:
        Case-folded local name, with common namespace aliases removed.
    """
    name = _TEMPLATE_SPACES.sub(" ", str(value)).strip().casefold()
    prefix, _, title = name.partition(":")
    return title.strip() if prefix in _TEMPLATE_NAMESPACES else name


def _entry_prose(text: str) -> bool:
    """Recognize sentence-bearing text inside a structured entry.

    Returns:
        Whether visible text can contribute prose rather than a label.
    """
    if "''" in text:
        text = _EMPHASIS.sub("", text)
    return (
        _SENTENCE_END.search(_ABBREVIATION.sub("", text.rstrip())) is not None
        and not _FIELD_LABEL.match(text)
        and count_chinese_units(text) >= _MIN_ENTRY_UNITS
    )


def _tag_start(tag: Tag) -> int:
    """Locate contents after an exact HTML or wiki tag opening.

    Returns:
        The character offset of the tag's contents in its serialization.
    """
    prefix = tag.wiki_markup or ("</" if tag.invalid else "<") + str(tag.tag)
    separator = tag.wiki_style_separator or ("" if tag.wiki_markup else ">")
    return (
        len(prefix)
        + sum(len(str(attr)) for attr in tag.attributes)
        + len((tag.padding or "") + separator)
    )


def _hidden(tag: Tag, name: str) -> bool:
    """Check local markup that hides text or keeps it outside prose.

    Returns:
        Whether the tag and its contents must be skipped.
    """
    return (
        name in _HIDDEN_TAGS
        or not is_visible(name)
        or tag.has("hidden")
        or (
            tag.has("class")
            and bool(
                _HIDDEN_CLASSES.intersection(
                    str(tag.get("class").value).split()
                )
            )
        )
        or (
            tag.has("style")
            and bool(_HIDDEN_STYLE.search(str(tag.get("style").value)))
        )
    )


def _clean(text: str, offsets: list[int] | None) -> str:
    """Remove residual markup and preserve the remaining positions.

    Returns:
        Whitespace-normalized visible prose.
    """
    for pattern, value in _CLEANUP:
        if offsets is not None:
            kept, cursor = [], 0
            for match in pattern.finditer(text):
                kept.extend(offsets[cursor : match.start()])
                kept.extend([-1] * len(value))
                cursor = match.end()
            kept.extend(offsets[cursor:])
            offsets[:] = kept
        text = pattern.sub(value, text)
    stripped = text.strip()
    if offsets is not None:
        start = len(text) - len(text.lstrip())
        offsets[:] = offsets[start : start + len(stripped)]
    return stripped


@dataclass(slots=True)
class _Block:
    """Buffer visible fragments subject to a single structural rule."""

    base: Mode
    mode: Mode
    offsets: list[int] | None
    parts: list[str] = field(default_factory=list)
    wiki_item: bool = False
    entry_words: bool = False

    def append(
        self,
        text: str,
        start: int,
        *,
        entity: bool = False,
        linked: bool = False,
    ) -> None:
        """Append text with literal or shared source positions."""
        self.parts.append(text)
        if self.mode == "entry" and not linked and not self.entry_words:
            self.entry_words = any(character.isalpha() for character in text)
        if self.offsets is not None:
            self.offsets.extend(
                [start] * len(text)
                if entity
                else range(start, start + len(text))
            )


class _Projection:
    """Project visible prose with optional source offsets."""

    def __init__(
        self, profile: ProseProfile, offsets: list[int] | None
    ) -> None:
        self.profile = profile
        self.offsets = offsets
        self.parts: list[str] = []
        self.prose_templates = {
            _template_name(name) for name in profile.prose_templates
        }
        self.structured = {
            _template_name(name): keys
            for name, keys in profile.structured_templates
        }

    def finish(self, block: _Block) -> None:
        """Keep buffered text if its source structure admits it."""
        value = "".join(block.parts)
        if value.strip() and (
            block.mode == "paragraph"
            or (block.entry_words and _entry_prose(value))
        ):
            if self.offsets is not None:
                if self.parts:
                    self.offsets.append(-1)
                self.offsets.extend(block.offsets)
            self.parts.append(value)
        block.parts.clear()
        block.entry_words = False
        if block.offsets is not None:
            block.offsets.clear()

    def section(
        self, code: Wikicode, start: int, mode: Mode, *, root: bool = False
    ) -> None:
        """Read one block and preserve its own structural boundaries."""
        block = _Block(mode, mode, [] if self.offsets is not None else None)
        self.walk(code, start, block, root=root)
        self.finish(block)

    def text(
        self, block: _Block, value: str, start: int, *, linked: bool
    ) -> None:
        """End a wiki list item at its next source newline."""
        if block.wiki_item and (newline := value.find("\n")) >= 0:
            block.append(value[:newline], start, linked=linked)
            self.finish(block)
            block.mode, block.wiki_item = block.base, False
            start += newline + 1
            value = value[newline + 1 :]
        block.append(value, start, linked=linked)

    def template(
        self, node: Template, start: int, block: _Block, *, linked: bool
    ) -> None:
        """Read the displayed fields of supported local templates."""
        name = _template_name(node.name)
        inline = _INLINE_FIELDS.get(name)
        structure = self.structured.get(name, ())
        prose = (
            self.profile.prose_parameters
            if name in self.prose_templates
            else None
        )
        if inline is None and not structure and prose is None:
            return
        fields = {}
        cursor = start + 2 + len(str(node.name))
        for parameter in node.params:
            cursor += 1
            label = str(parameter.name)
            shift = len(label) + 1 if parameter.showkey else 0
            key = _PARAMETER_SEPARATORS.sub("", label.strip()).casefold()
            fields[key] = (parameter.value, cursor + shift)
            cursor += shift + len(str(parameter.value))
        if inline is not None:
            if inline in fields:
                self.walk(*fields[inline], block, linked=linked)
            return
        if linked:
            return
        self.finish(block)
        for key, (value, offset) in fields.items():
            if prose is not None and prose.fullmatch(key):
                self.section(value, offset, "paragraph")
            elif key in structure or ("*" in structure and key.isdecimal()):
                self.section(value, offset, "entry")

    def tag(
        self, node: Tag, start: int, block: _Block, *, linked: bool
    ) -> None:
        """Apply source table, paragraph and list boundaries."""
        name = str(node.tag).strip().casefold()
        if node.wiki_markup in _WIKI_LIST:
            self.finish(block)
            block.mode = "label" if name == "dt" else "entry"
            block.wiki_item = True
            return
        if name == "br":
            self.finish(block)
            return
        if _hidden(node, name) or name in {"caption", "dt", "th"}:
            return
        if (
            name == "td"
            and node.wiki_markup == "|"
            and str(node.contents).startswith("+")
        ):
            return
        offset = start + _tag_start(node) if self.offsets is not None else 0
        mode: Mode | None = None
        if name in {
            "table",
            "tr",
            "thead",
            "tbody",
            "tfoot",
            "ul",
            "ol",
            "dl",
        }:
            mode = "label"
        elif name in {"dd", "li", "td"}:
            mode = "entry"
        elif name in {"blockquote", "p"}:
            mode = "paragraph"
        if mode is None:
            self.walk(node.contents, offset, block, linked=linked)
        else:
            self.finish(block)
            self.section(node.contents, offset, mode)

    def link(
        self, node: Wikilink | ExternalLink, start: int, block: _Block
    ) -> None:
        """Supply link labels outside media and category links."""
        if isinstance(node, ExternalLink):
            if node.brackets and node.title:
                offset = (
                    start + 1 + len(str(node.url)) + (not node.suppress_space)
                )
                self.walk(node.title, offset, block, linked=True)
            return
        title = str(node.title)
        namespace, separator, _ = title.strip().partition(":")
        if separator and namespace.strip().casefold() in _NON_PROSE_LINKS:
            return
        if node.text is None:
            self.walk(node.title, start + 2, block, linked=True)
        else:
            self.walk(node.text, start + 3 + len(title), block, linked=True)

    def walk(
        self,
        code: Wikicode,
        start: int,
        block: _Block,
        *,
        root: bool = False,
        linked: bool = False,
    ) -> None:
        """Dispatch visible nodes with their source positions."""
        for node in code.nodes:
            match node:
                case Text():
                    self.text(block, str(node), start, linked=linked)
                case HTMLEntity():
                    block.append(
                        node.normalize(), start, entity=True, linked=linked
                    )
                case Heading(title=title):
                    self.finish(block)
                    if (
                        root
                        and title.strip_code().strip().casefold()
                        in self.profile.non_prose_headings
                    ):
                        break
                case Tag():
                    self.tag(node, start, block, linked=linked)
                case Wikilink() | ExternalLink():
                    self.link(node, start, block)
                case Template():
                    self.template(node, start, block, linked=linked)
            if self.offsets is not None:
                start += len(str(node))


def extract_prose(
    text: str,
    *,
    profile: ProseProfile,
    source_offsets: list[int] | None = None,
) -> str:
    """Extract visible prose without using the article's assessment.

    Args:
        text: Complete source wikitext.
        profile: Trailing section and visible template field rules.
        source_offsets: Output positions, with -1 for inserted spaces.

    Returns:
        Whitespace-normalized prose with structural fields removed.
    """
    if source_offsets is not None:
        source_offsets.clear()
    projection = _Projection(profile, source_offsets)
    code = mwparserfromhell.parse(text, skip_style_tags=True)
    projection.section(code, 0, "paragraph", root=True)
    return _clean(" ".join(projection.parts), source_offsets)
