"""Score surviving tokens by reference-excluded source bytes.

Call with exact revision wikitext and ordered surviving tokens.
Reference markup is masked by parser-node identity before alignment;
repeated source strings retain their individual positions.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from mwparserfromhell.nodes import Heading, Tag, Template, Text

from shared.support.prose import extract_prose
from shared.support.words import chinese_unit_positions
from tasks.prose import PROFILE

if TYPE_CHECKING:
    from collections.abc import Iterator

    from mwparserfromhell.nodes import Node
    from mwparserfromhell.wikicode import Wikicode
    from pywikibot.site import BaseSite

_REFERENCE_TAGS = frozenset({"ref", "references"})
_LITERAL_TAGS = frozenset({"nowiki", "source", "syntaxhighlight"})
_REFERENCE_TEMPLATES = frozenset({
    "reflist",
    "references",
    "reference list",
    "reference-list",
    "参考文献",
    "參考文獻",
    "参考资料",
    "參考資料",
})
_REFERENCE_HEADINGS = frozenset({
    "references",
    "bibliography",
    "works cited",
    "notes",
    "footnotes",
    "sources",
    "参考文献",
    "參考文獻",
    "参考资料",
    "參考資料",
    "参考来源",
    "參考來源",
    "注释",
    "註釋",
    "脚注",
    "腳註",
})
_UNPARSED_REFERENCE = re.compile(
    r"<\s*/?\s*(?:ref|references)\b",
    flags=re.IGNORECASE,
)
_MAX_PROSE_BYTES = 4 * 1024 * 1024


def _active_nodes(code: Wikicode) -> Iterator[Node]:
    """Walk parser nodes without interpreting literal tag contents.

    Yields:
        Source nodes in depth-first order, retaining node identity.
    """
    for node in code.nodes:
        yield node
        if isinstance(node, Tag) and str(node.tag).strip().casefold() in (
            _LITERAL_TAGS
        ):
            continue
        for child in node.__children__():
            yield from _active_nodes(child)


def _reference_template(node: Template) -> bool:
    """Recognize citation and reference-list template calls.

    Returns:
        Whether the complete template invocation belongs to references.
    """
    name = " ".join(str(node.name).replace("_", " ").split()).casefold()
    for prefix in ("template:", "模板:", "subst:", "safesubst:"):
        name = name.removeprefix(prefix).strip()
    return (
        name in _REFERENCE_TEMPLATES
        or name == "citation"
        or name.startswith(("cite", "引用"))
    )


def _mask_reference_sections(code: Wikicode) -> None:
    """Mask audited reference sections through the next peer heading.

    Nested subsections remain part of their enclosing reference section.
    Only exact normalized headings match; a later peer or higher heading
    returns to ordinary scoring.

    Args:
        code: Source parser tree whose node positions must be preserved.
    """
    reference_level = None
    excluded = []
    for node in code.nodes:
        if isinstance(node, Heading):
            if reference_level is not None and node.level <= reference_level:
                reference_level = None
            heading = " ".join(str(node.title).split()).casefold()
            if reference_level is None and heading in _REFERENCE_HEADINGS:
                reference_level = node.level
        if reference_level is not None:
            excluded.append(node)
    for node in reversed(excluded):
        code.replace(node, Text("\0" * len(str(node))), recursive=False)


def _reference_mask(text: str) -> str:
    """Replace reference nodes with nulls at their original positions.

    Returns:
        Same-length wikitext with references masked. Comments remain.

    Raises:
        ValueError: Malformed reference markup cannot be classified.
    """
    code = mwparserfromhell.parse(text)
    _mask_reference_sections(code)
    for node in reversed(list(_active_nodes(code))):
        excluded = (
            isinstance(node, Tag)
            and str(node.tag).strip().casefold() in _REFERENCE_TAGS
        ) or (isinstance(node, Template) and _reference_template(node))
        if excluded:
            # Preserve identical strings at other source positions.
            code.replace(node, Text("\0" * len(str(node))), recursive=True)
    if any(
        isinstance(node, Text) and _UNPARSED_REFERENCE.search(str(node))
        for node in _active_nodes(code)
    ):
        message = "Unparsed reference markup prevents safe byte scoring."
        raise ValueError(message)
    masked = str(code)
    if len(masked) != len(text):
        message = "Reference masking changed source positions."
        raise ValueError(message)
    return masked


def english_prose_words(
    text: str, site: BaseSite, *, include_template_values: bool
) -> int:
    """Count visible English words outside references and citations.

    Returns:
        A word count for this exact source and list-template policy.
    """
    prose = extract_prose(
        _reference_mask(text).replace("\0", " "),
        site=site,
        profile=PROFILE,
        include_template_values=include_template_values,
    )
    return sum(1 for _ in chinese_unit_positions(prose))


def _prose_scores(
    wikitext: str,
    site: BaseSite,
    *,
    include_template_values: bool,
    count_words: bool,
) -> dict[int, int] | None:
    """Index the article list's prose units by their source positions.

    Returns:
        Counts by original position, or unknown if alignment fails.
    """
    if len(wikitext.encode()) > _MAX_PROSE_BYTES:
        return None
    offsets: list[int] = []
    try:
        text = extract_prose(
            wikitext,
            site=site,
            profile=PROFILE,
            include_template_values=include_template_values,
            source_offsets=offsets,
        )
    except ValueError:
        return None
    counts = {}
    for index, size in chinese_unit_positions(text):
        offset = offsets[index]
        if offset < 0:
            return None
        counts[offset] = counts.get(offset, 0) + (1 if count_words else size)
    return counts


def _weights(
    tokens: pl.Series,
    source: str,
    mask: str,
    prose: dict[int, int] | None,
) -> Iterator[tuple[int, int, int, int | None]]:
    """Match exact code points in a single pass with bounded memory.

    Yields:
        Eligible bytes, eligible characters, raw bytes and prose units
        for each token. Whitespace has no token owner.

    Raises:
        ValueError: An input token differs from the original source.
    """
    positions = (i for i, char in enumerate(source) if not char.isspace())
    for token in tokens:
        eligible = characters = raw = units = 0
        for char in token:
            if char.isspace():
                continue
            offset = next(positions, None)
            if offset is None or source[offset] != char:
                message = "Token does not align with its original source."
                raise ValueError(message)
            size = len(char.encode())
            raw += size
            if mask[offset] == char:
                eligible += size
                characters += 1
            if prose is not None:
                units += prose.get(offset, 0)
        if not raw:
            message = "Token requires non-whitespace content."
            raise ValueError(message)
        yield eligible, characters, raw, units if prose is not None else None
    if next(positions, None) is not None:
        message = "Tokens leave unmatched non-whitespace source."
        raise ValueError(message)


def score_tokens(
    tokens: pl.DataFrame,
    wikitext: str,
    *,
    site: BaseSite | None = None,
    include_template_values: bool = False,
    count_words: bool = False,
) -> tuple[pl.DataFrame, int]:
    """Count source bytes and characters for surviving tokens.

    Args:
        tokens: Ordered final-revision tokens with text strings.
            Editor, origin and other supplied columns remain unchanged.
        wikitext: Exact original source of that same final revision.
        site: Supplies template normalization for optional prose counts.
        include_template_values: Match the article list's expanded
            extraction for list grades.
        count_words: Return unweighted words in ``prose_words`` for
            the English article directory.

    Returns:
        Original rows with UInt32 counts and the full eligible byte
        denominator including unowned whitespace. Raw bytes
        include references. For the other counts, references,
        reference-list/citation templates and audited reference sections
        score zero. Comments and other markup remain attributable.
        Whitespace lacks token ownership and scores zero here while
        remaining in the separate eligible-byte denominator. Prose units
        count against the token owning a CJK letter or the start of a
        Western word or number. They remain unknown without the exact
        prose projection.

    Raises:
        ValueError: Coverage, markup or casing prevents exact alignment.
    """
    if (
        not isinstance(wikitext, str)
        or "\0" in wikitext
        or tokens.schema.get("text") != pl.String
        or tokens["text"].null_count()
    ):
        message = "Byte scoring requires original source and token strings."
        raise ValueError(message)
    masked = _reference_mask(wikitext)
    prose = (
        _prose_scores(
            masked.replace("\0", " ") if count_words else wikitext,
            site,
            include_template_values=include_template_values,
            count_words=count_words,
        )
        if site is not None
        else None
    )
    weights = pl.DataFrame(
        _weights(tokens["text"], wikitext, masked, prose),
        schema=dict.fromkeys(
            (
                "bytes",
                "characters",
                "raw_bytes",
                "prose_words" if count_words else "prose_characters",
            ),
            pl.UInt32,
        ),
        orient="row",
    )
    return tokens.hstack(weights), len(masked.replace("\0", "").encode())
