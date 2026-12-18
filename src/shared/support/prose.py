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
from shared.support.words import chinese_unit_positions, count_chinese_units

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from mwparserfromhell.wikicode import Wikicode

type Mode = Literal["paragraph", "entry", "note", "release", "label"]
type EstimateRange = tuple[int, int]
type _Argument = tuple[Wikicode, int]

_PARAMETER_SEPARATORS = re.compile(r"[_ -]+")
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
_TABLE_GROUPS = frozenset({"tr", "thead", "tbody", "tfoot"})
_LIST_CONTAINERS = frozenset({"ul", "ol", "dl"})
_TAG_MODES: dict[str, Mode] = {
    **dict.fromkeys(_TABLE_GROUPS | _LIST_CONTAINERS | {"table"}, "label"),
    **dict.fromkeys(("dd", "li", "td"), "entry"),
    **dict.fromkeys(("blockquote", "p"), "paragraph"),
}
_SENTENCE_END = re.compile(
    r"[。\uff01\uff1f]|[.!?](?=$|[\s\"'”\u2019\uff09)」』】])"
)
_MIN_SENTENCE_UNITS = 6
_MIN_LONG_UNITS = 24
_MIN_ESTIMATE_UNITS = 4
_ESTIMATE_DIVISOR = 2
_MAX_ESTIMATE_UNITS = 12
_MAX_INLINE_UNITS = 12
_ABBREVIATION = re.compile(
    r"\b(?:inc|ltd|corp|co|jr|sr|mr|mrs|ms|dr|vs|no)\.(?=\W|$)",
    re.IGNORECASE,
)
_EMPHASIS = re.compile(r"'{2,}")
_EMPHASIS_SPAN = re.compile(r"'{2,}[^\n]*?'{2,}")
_FIELD_LABEL = re.compile(
    r"^\s*(?:(?:[開开][發发]商|[發发]行商|[發发]行日期|[發发]售日期|"
    r"[遊游][戲戏]平台|平台|[類类]型|[別别]名|配音|[聲声]優|"
    r"developers?|publishers?|release dates?|platforms?|genres?|"
    r"voiced by|voice actors?|alternate titles?)\s*[:\uff1a]|"
    r"(?:日文|英文|中文|原文|[簡简]体中文|繁[體体]中文)"
    r"(?:[標标][題题]|名[稱称]|名)\s*(?:[:\uff1a]|[為为]|是))",
    re.IGNORECASE,
)
_NOTE_LABELS = (
    r"[備备][註注]|[註注][釋释解]|[說说]明|[簡简]介|描述|摘要|[劇剧]情|"
    r"[評评][價价]|notes?|remarks?|description|summary|plot|reception"
)
_NOTE_HEADING = re.compile(rf"(?:{_NOTE_LABELS})", re.IGNORECASE)
_NOTE_PARAMETER = re.compile(
    rf"(?:{_NOTE_LABELS}|shortsummary|episodesummary|梗概)[0-9]*",
    re.IGNORECASE,
)
_NOTE_PREFIX = re.compile(
    rf"^\s*(?:{_NOTE_LABELS})\s*[:\uff1a]", re.IGNORECASE
)
_RELATION = re.compile(
    r"(?:的(?:前[傳传]|後[傳传]|后传|外[傳传]|[續续]作|[重復复][製制]版)|"
    r"[重復复][製制]自|移植[到至]|改[編编]自|[僅仅]在.{1,24}[發发][售行]|"
    r"^(?:\s*(?:also\s+)?(?:developed|published|released|remade|ported|"
    r"localized|localised)\s+(?:by|for|on|in|as|to)\b|"
    r"\s*(?:(?:a|the|full)\s+)?(?:prequel|sequel|remake|port)\s+(?:of|to)\b))",
    re.IGNORECASE,
)
_RELEASE_EVENT = re.compile(
    r"^\s*(?:18|19|20|21)[0-9]{2}(?:\s*年)?\s*[-\u2013\u2014\uff0d:\uff1a]\s*"
)
_CATALOG_ONLY = re.compile(
    r"\s*(?:n/?a\.?|tba|tbd|unknown|none|未[知定]|待定|[無无]|"
    r"(?:isbn(?:-1[03])?|issn|doi|upc|ean|asin)\s*[-:\s]*[0-9].*|"
    r"(?:[\d\s./,\u2013\u2014:\uff0d!?。\uff01\uff1f年月日-]|jan(?:uary)?|feb(?:ruary)?|"
    r"mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)+)\s*",
    re.IGNORECASE,
)
_CONVERSION_RULE = re.compile(
    r"^\s*(?:-\{\s*(?:[A-Z][;|]\s*)?)?zh(?:-[a-z]+)+\s*[:\uff1a]",
    re.IGNORECASE,
)
_METADATA_PARAMETER = re.compile(
    r"(?:title|name|label|authors?|chapter|journal|work|source|"
    r"alt(?:text)?|caption|image(?:class|size)?|"
    r"cover|logo|developer|publisher|producer|director|designer|artist|"
    r"composer|writer|platforms?|genre|modes?|(?:first|latest)?release(?:d|date|version)|"
    r"(?:original|publication|access|archive)?date|year|time|country|region|"
    r"class|style|width|height|align|id|url|website|link|ref|refs|"
    r"(?:archive|access|chapter|title|source)url|doi|isbn|issn|pmid|pmc|"
    r"[標标][題题]|名稱|名称|作者|日期|時間|时间|平台|[標标]籤|标签|"
    r"[發发][行售](?:日期|時間|时间|商)|[開开][發发]商|[類类]型|"
    r"[圖图](?:片|像|[說说])|圖片說明|图片说明)[0-9]*"
)
_CITATION_MARKERS = frozenset({
    "accessdate",
    "archiveurl",
    "archivedate",
    "doi",
    "isbn",
    "issn",
    "pmid",
    "pmc",
})
_BIBLIOGRAPHIC_FIELDS = frozenset({
    "title",
    "url",
    "author",
    "journal",
    "work",
})
_LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(?:-[a-z0-9]{2,8})*")
_INLINE_OPTIONS = {"1", "2", "link", "links", "italic"}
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
    """Configure the trailing sections that end prose extraction.

    Attributes:
        non_prose_headings: Headings that begin the excluded tail.
    """

    non_prose_headings: frozenset[str] = frozenset()


def _catalog_value(text: str) -> bool:
    """Check for catalogue data and conversion markup.

    Returns:
        Whether ordinary prose scoring should skip the fragment.
    """
    return bool(_CATALOG_ONLY.fullmatch(text) or _CONVERSION_RULE.match(text))


def _entry_prose(text: str) -> bool:
    """Recognize a sentence or a long structured description.

    Returns:
        Whether visible text can contribute prose rather than a label.
    """
    plain = _EMPHASIS.sub("", text).strip()
    if _FIELD_LABEL.match(plain) or _catalog_value(plain):
        return False
    return (
        _SENTENCE_END.search(_ABBREVIATION.sub("", plain)) is not None
        and count_chinese_units(plain) >= _MIN_SENTENCE_UNITS
    ) or (
        count_chinese_units(_EMPHASIS_SPAN.sub(" ", text)) >= _MIN_LONG_UNITS
    )


def _entry_mode(base: Mode) -> Mode:
    """Preserve field context within list items.

    Returns:
        The note or release mode, otherwise ordinary entry mode.
    """
    return base if base in {"note", "release"} else "entry"


def _estimate_start(text: str, mode: Mode, *, entry_words: bool) -> int | None:
    """Find the source fragment eligible for a prose estimate.

    Returns:
        Offset after the field label, or none for catalogue-only text.
    """
    if mode == "release":
        release = _RELEASE_EVENT.match(text)
        if release is None or not any(
            character.isalpha() and character not in "年月日"
            for character in text[release.end() :]
        ):
            return None
        start = 0
    else:
        if mode not in {"note", "entry"} or not entry_words:
            return None
        label = _NOTE_PREFIX.match(text)
        if mode == "note":
            label = label or _FIELD_LABEL.match(text)
        elif label is None and (
            _FIELD_LABEL.match(text) or not _RELATION.search(text)
        ):
            return None
        start = label.end() if label else 0
    value = _EMPHASIS.sub("", text[start:]).strip()
    if _catalog_value(value) or (
        count_chinese_units(value) < _MIN_ESTIMATE_UNITS
    ):
        return None
    return start


def prose_unit_positions(
    text: str, estimates: Sequence[EstimateRange], *, count_words: bool
) -> Iterator[tuple[int, int]]:
    """Score prose and estimates at their actual character positions.

    Yields:
        Position and credited units in the chosen wiki's counting scale.
    """
    ranges = iter(estimates)
    terminal = (len(text), len(text))
    start, end = next(ranges, terminal)
    accumulated = 0
    for position, units in chinese_unit_positions(text):
        while position >= end:
            start, end = next(ranges, terminal)
            accumulated = 0
        size = 1 if count_words else units
        if position >= start:
            before = min(accumulated // _ESTIMATE_DIVISOR, _MAX_ESTIMATE_UNITS)
            accumulated += size
            size = (
                min(accumulated // _ESTIMATE_DIVISOR, _MAX_ESTIMATE_UNITS)
                - before
            )
        if size:
            yield position, size


def _template_arguments(node: Template, start: int) -> dict[str, _Argument]:
    """Locate each last effective argument in its original spelling.

    Returns:
        Argument values and their exact source positions.
    """
    fields = {}
    cursor = start + 2 + len(str(node.name))
    for parameter in node.params:
        cursor += 1
        label = str(parameter.name)
        shift = len(label) + 1 if parameter.showkey else 0
        fields[label.strip()] = (parameter.value, cursor + shift)
        cursor += shift + len(str(parameter.value))
    return fields


def _inline_argument(fields: dict[str, _Argument]) -> _Argument | None:
    """Recognize a short label or a language-tagged inline argument.

    Returns:
        A simple argument that can continue the surrounding sentence.
    """
    first = fields.get("1")
    language = (
        first is not None
        and "2" in fields
        and fields.keys() <= _INLINE_OPTIONS
        and _LANGUAGE_CODE.fullmatch(str(first[0]).strip()) is not None
    )
    if language:
        argument = fields["2"]
    elif len(fields) == 1:
        key, argument = next(iter(fields.items()))
        if _METADATA_PARAMETER.fullmatch(
            _PARAMETER_SEPARATORS.sub("", key).casefold()
        ):
            return None
    else:
        return None
    code, _ = argument
    text = str(code)
    if "\n" in text or not all(
        isinstance(node, (Text, Wikilink, HTMLEntity)) for node in code.nodes
    ):
        return None
    if not language and (
        count_chinese_units(text) > _MAX_INLINE_UNITS
        or _SENTENCE_END.search(text) is not None
        or _catalog_value(text)
    ):
        return None
    return argument


def _line_has_text(parts: list[str]) -> bool:
    """Test whether a candidate can continue the active source line.

    Returns:
        Whether the preceding line fragment contains words.
    """
    for part in reversed(parts):
        if any(character.isalpha() for character in part.rsplit("\n", 1)[-1]):
            return True
        if "\n" in part:
            break
    return False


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
    table: _TableColumns | None = None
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
        if (
            self.mode in {"entry", "note", "release"}
            and not linked
            and not self.entry_words
        ):
            self.entry_words = any(character.isalpha() for character in text)
        if self.offsets is not None:
            self.offsets.extend(
                [start] * len(text)
                if entity
                else range(start, start + len(text))
            )


def _caption_cell(tag: Tag) -> bool:
    """Identify a wiki caption represented as a table cell.

    Returns:
        Whether the cell is a caption.
    """
    return tag.wiki_markup == "|" and str(tag.contents).startswith("+")


@dataclass(slots=True)
class _TableColumns:
    """Identify note columns in a simple table layout."""

    width: int = 0
    notes: tuple[int, ...] = ()
    ambiguous: bool = False

    def note_cells(self, code: Wikicode) -> set[int]:
        """Recognize headers and match note cells in a data row.

        A spanning cell can change the alignment of subsequent rows.
        Stop using column roles for the rest of such a table.

        Returns:
            Parser identities of descriptive cells in this block.
        """
        if self.ambiguous:
            return set()
        cells = [
            node
            for node in code.nodes
            if isinstance(node, Tag)
            and str(node.tag).casefold() in {"td", "th"}
            and not _caption_cell(node)
        ]
        if not cells:
            return set()
        if any(cell.has("rowspan") or cell.has("colspan") for cell in cells):
            self.ambiguous = True
            return set()
        if all(str(cell.tag).casefold() == "th" for cell in cells):
            self.width = len(cells)
            self.notes = tuple(
                index
                for index, cell in enumerate(cells)
                if (
                    not cell.has("scope")
                    or str(cell.get("scope").value).casefold() == "col"
                )
                and _NOTE_HEADING.fullmatch(cell.contents.strip_code().strip())
            )
            return set()
        if len(cells) != self.width:
            return set()
        return {id(cells[index]) for index in self.notes}


class _Projection:
    """Project visible prose with optional source offsets."""

    def __init__(
        self,
        profile: ProseProfile,
        offsets: list[int] | None,
        estimates: list[EstimateRange] | None,
    ) -> None:
        self.profile = profile
        self.offsets = offsets
        self.estimates = estimates
        self.parts: list[str] = []
        self.length = 0

    def finish(self, block: _Block) -> None:
        """Keep buffered text if its source structure admits it."""
        value = "".join(block.parts)
        if value.strip():
            full = block.mode == "paragraph" or (
                block.entry_words and _entry_prose(value)
            )
            start = (
                0
                if full
                else _estimate_start(
                    value, block.mode, entry_words=block.entry_words
                )
            )
            if start is not None:
                positions = block.offsets
                if positions is not None and start:
                    del positions[:start]
                visible = _clean(value[start:], positions)
                if visible:
                    self._keep(visible, positions, estimate=not full)
        block.parts.clear()
        block.entry_words = False
        if block.offsets is not None:
            block.offsets.clear()

    def _keep(
        self, value: str, positions: list[int] | None, *, estimate: bool
    ) -> None:
        """Record a normalized fragment and its positions."""
        if self.offsets is not None and positions is not None:
            if self.parts:
                self.offsets.append(-1)
            self.offsets.extend(positions)
        start = self.length + bool(self.parts)
        self.length = start + len(value)
        if estimate and self.estimates is not None:
            self.estimates.append((start, self.length))
        self.parts.append(value)

    def section(
        self,
        code: Wikicode,
        start: int,
        mode: Mode,
        *,
        root: bool = False,
        table: _TableColumns | None = None,
    ) -> None:
        """Read one block and preserve its own structural boundaries."""
        block = _Block(
            mode, mode, [] if self.offsets is not None else None, table
        )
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
        """Read source arguments without using template identities."""
        if not node.params or str(node.name).lstrip().startswith("#"):
            return
        fields = _template_arguments(node, start)
        if (
            linked or (block.mode != "label" and _line_has_text(block.parts))
        ) and (argument := _inline_argument(fields)) is not None:
            self.walk(*argument, block, linked=linked)
            return
        if linked:
            return
        self._template_sections(fields, block)

    def _template_sections(
        self, fields: dict[str, _Argument], block: _Block
    ) -> None:
        """Apply ordinary structured rules to candidate arguments."""
        arguments = [
            (_PARAMETER_SEPARATORS.sub("", key).casefold(), value, offset)
            for key, (value, offset) in fields.items()
        ]
        keys = {key for key, _, _ in arguments}
        if keys & _CITATION_MARKERS and keys & _BIBLIOGRAPHIC_FIELDS:
            return
        candidates = [
            (key, value, offset)
            for key, value, offset in arguments
            if not _METADATA_PARAMETER.fullmatch(key)
        ]
        if candidates:
            self.finish(block)
        for key, value, offset in candidates:
            mode = _entry_mode(block.base)
            if key == "release":
                mode = "release"
            elif _NOTE_PARAMETER.fullmatch(key):
                mode = "note"
            self.section(value, offset, mode, root=True)

    def tag(
        self,
        node: Tag,
        start: int,
        block: _Block,
        *,
        linked: bool,
        note: bool,
    ) -> None:
        """Apply source table, paragraph and list boundaries."""
        name = str(node.tag).strip().casefold()
        if node.wiki_markup in _WIKI_LIST:
            self.finish(block)
            block.mode = "label" if name == "dt" else _entry_mode(block.base)
            block.wiki_item = True
            return
        if name == "br":
            self.finish(block)
            return
        if _hidden(node, name) or name in {"caption", "dt", "th"}:
            return
        if name == "td" and _caption_cell(node):
            return
        offset = start + _tag_start(node) if self.offsets is not None else 0
        mode = _TAG_MODES.get(name)
        if mode is None:
            self.walk(node.contents, offset, block, linked=linked)
            return
        self.finish(block)
        self._tag_section(node, name, offset, block, mode, note=note)

    def _tag_section(  # ruff: ignore[too-many-arguments] - Already identified tag and mode.
        self,
        node: Tag,
        name: str,
        offset: int,
        block: _Block,
        mode: Mode,
        *,
        note: bool,
    ) -> None:
        """Start a prose block with the identified source context."""
        columns = None
        if name == "table":
            columns = _TableColumns()
        elif name in _TABLE_GROUPS:
            columns = block.table
        elif mode == "entry":
            mode = "note" if note else _entry_mode(block.base)
        elif name in _LIST_CONTAINERS and block.base in {"note", "release"}:
            mode = block.base
        self.section(node.contents, offset, mode, table=columns)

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
        notes = (
            block.table.note_cells(code) if block.table is not None else set()
        )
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
                    self.tag(
                        node,
                        start,
                        block,
                        linked=linked,
                        note=id(node) in notes,
                    )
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
    estimates: list[EstimateRange] | None = None,
) -> str:
    """Extract visible prose without using the article's assessment.

    Args:
        text: Complete source wikitext.
        profile: Trailing section rules.
        source_offsets: Output positions, with -1 for inserted spaces.
        estimates: Ranges in the visible text for discounted facts.

    Returns:
        Normalized text admitted by the prose and estimate rules.
    """
    if source_offsets is not None:
        source_offsets.clear()
    if estimates is not None:
        estimates.clear()
    projection = _Projection(profile, source_offsets, estimates)
    code = mwparserfromhell.parse(text, skip_style_tags=True)
    projection.section(code, 0, "paragraph", root=True)
    return " ".join(projection.parts)
