"""Score surviving WikiWho tokens by reference-excluded source bytes.

Call with exact listing-revision wikitext and ordered surviving tokens.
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


def eligible_bytes(wikitext: str) -> int:
    """Measure reference-excluded source including comments and spaces.

    Args:
        wikitext: Exact listing-revision source for token alignment.

    Returns:
        Full eligible UTF-8 byte count. Whitespace contributes to this
        denominator even when WikiWho omits its ownership provenance.
        The difference from summed token scores stays unattributed.

    Raises:
        ValueError: Source has nulls or references are unclassifiable.
    """
    if not isinstance(wikitext, str) or "\0" in wikitext:
        message = "Eligible byte counts require null-free source text."
        raise ValueError(message)
    return sum(
        len(original.encode())
        for original, retained in zip(
            wikitext,
            _reference_mask(wikitext),
            strict=True,
        )
        if original == retained
    )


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


def _source_scores(
    text: str,
    masked: str,
    prose: dict[int, int] | None,
) -> tuple[str, list[int], list[int], list[int], list[int] | None]:
    """Map normalized positions to cumulative byte and character counts.

    WikiWho's upstream ``wikiwho.py`` lowercases complete revisions;
    ``utils.py`` splits spaces/newlines and strips paragraph/sentence
    boundaries. Compact whitespace permits those splits without changing
    non-whitespace order. Case folding and Unicode normalization are not
    applied. Ambiguous length-changing or contextual lowercase mappings
    fail rather than assigning an original character to the wrong token.

    Returns:
        Compact source and cumulative totals for all three measures.

    Raises:
        ValueError: Lowercasing cannot preserve character positions.
    """
    lowered = [character.lower() for character in text]
    if any(len(value) != 1 for value in lowered) or "".join(lowered) != (
        text.lower()
    ):
        message = "Contextual Unicode casing prevents exact token alignment."
        raise ValueError(message)
    compact = []
    prefix = [0]
    character_counts = [0]
    raw_bytes = [0]
    characters = zip(text, lowered, masked, strict=True)
    prose_counts = [0] if prose is not None else None
    for offset, (original, normalized, retained) in enumerate(characters):
        if original.isspace():
            continue
        compact.append(normalized)
        eligible = retained == original
        size = len(original.encode())
        raw_bytes.append(raw_bytes[-1] + size)
        prefix.append(prefix[-1] + (size if eligible else 0))
        character_counts.append(character_counts[-1] + int(eligible))
        if prose_counts is not None:
            prose_counts.append(prose_counts[-1] + prose.get(offset, 0))
    return "".join(compact), prefix, character_counts, raw_bytes, prose_counts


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


def score_tokens(
    tokens: pl.DataFrame,
    wikitext: str,
    *,
    site: BaseSite | None = None,
    include_template_values: bool = False,
    count_words: bool = False,
) -> pl.DataFrame:
    """Count source bytes and characters for surviving tokens.

    Args:
        tokens: Ordered final-revision WikiWho tokens with text strings.
            Editor, origin and other supplied columns remain unchanged.
        wikitext: Exact original source of that same final revision.
        site: Supplies template normalization for optional prose counts.
        include_template_values: Match the article list's expanded
            extraction for list grades.
        count_words: Return unweighted words in ``prose_words`` for
            the English article directory.

    Returns:
        Original rows with UInt32 byte and character counts. Raw bytes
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
    source, prefix, characters, raw, prose_prefix = _source_scores(
        wikitext,
        masked,
        prose,
    )
    scores, counts, sizes, position = [], [], [], 0
    prose_counts = []
    for text in tokens["text"].to_list():
        compact = "".join(
            character for character in text if not character.isspace()
        )
        end = position + len(compact)
        if not text or source[position:end] != compact:
            message = "WikiWho tokens do not align with the exact source."
            raise ValueError(message)
        scores.append(prefix[end] - prefix[position])
        counts.append(characters[end] - characters[position])
        sizes.append(raw[end] - raw[position])
        if prose_prefix is not None:
            prose_counts.append(prose_prefix[end] - prose_prefix[position])
        position = end
    if position != len(source):
        message = "WikiWho tokens leave unmatched non-whitespace source."
        raise ValueError(message)
    return tokens.with_columns(
        pl.Series("bytes", scores, dtype=pl.UInt32),
        pl.Series("characters", counts, dtype=pl.UInt32),
        pl.Series("raw_bytes", sizes, dtype=pl.UInt32),
        (
            pl.Series(prose_counts, dtype=pl.UInt32)
            if prose_prefix is not None
            else pl.lit(None, dtype=pl.UInt32)
        ).alias("prose_words" if count_words else "prose_characters"),
    )
