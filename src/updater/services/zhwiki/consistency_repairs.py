"""Project prepared section-zero repairs for manual review.

Pass an exact checked section-zero input from the consistency collector.
The projection changes supplied template spans and parameters, ordering
literal banner slots by the prepared local guideline plan. Older saved
insertion boundaries remain supported. Runtime retains the complete
proposed header for manual preview or diff.
"""

from __future__ import annotations

import re
from itertools import pairwise
from operator import itemgetter

import mwparserfromhell
from mwparserfromhell.nodes import Template

from data.consistency import (
    ELECTRONIC_GAMES_BANNER,
    MAX_REPAIR_TEXT_BYTES,
    VIDEO_GAMES_BANNER,
    format_history_parameter,
    valid_repair_input,
)
from updater.edit_summary import EditSummary

_BANNER_START = "\0banner-start\0"
_BANNER_END = "\0banner-end\0"
_BANNER_GAP = re.compile(
    f"{_BANNER_END}[ \t]*(?:(\r\n|\r|\n)[ \t\r\n]*)?{_BANNER_START}",
)


def section0_edit_summary(record: dict) -> str:
    """Describe the prepared header repair for a manually reviewed edit.

    Args:
        record: Checked source and the plan used for projection.

    Returns:
        An attributed edit summary within the shared UTF-8 byte budget.
    """
    summary = EditSummary(_history_edit_summary(record))
    edits = record.get("banner_parameter_edits", [])
    if any(edit["replacement"] == VIDEO_GAMES_BANNER for edit in edits):
        summary.append(
            f"Rename {{{{{ELECTRONIC_GAMES_BANNER}}}}} "
            f"to {{{{{VIDEO_GAMES_BANNER}}}}}.",
        )
    if any(edit["replacement"] != VIDEO_GAMES_BANNER for edit in edits):
        summary.append("Clean up {{WikiProject Video games}} parameters.")
    if _banners_reordered(record):
        summary.append("Reorder the banners per [[WP:TALKORDER]].")
    return EditSummary.with_attribution(summary.render(), userscript=True)


def _history_edit_summary(record: dict) -> str:
    """Describe the history work recorded by a checked repair plan.

    Returns:
        An action sentence, or empty text for a banner-only repair.
    """
    parameters = record["parameters"]
    obsolete = record["obsolete_parameters"]
    legacy = " and ".join(
        template
        for field, template in (
            ("legacy_dyk_templates", "{{DYKtalk}}"),
            ("legacy_itn_templates", "{{ITNtalk}}"),
        )
        if record.get(field)
    )
    if not (parameters or obsolete or legacy):
        return ""
    hook_count = sum(
        key.startswith("dyk") and key.endswith("entry") for key in parameters
    )
    hooks = (
        "the Did you know hooks" if hook_count > 1 else "the Did you know hook"
    )
    if legacy:
        action = (
            f"Move {legacy} entries into {{{{Article history}}}}"
            if record["history_template"] is not None
            else f"Convert {legacy} to {{{{Article history}}}}"
        )
        return action + (f" and add {hooks}." if hook_count else ".")
    if record["history_template"] is None:
        action = "Add {{Article history}} with recorded homepage appearances"
        return action + (f" and {hooks}." if hook_count else ".")
    if hook_count and len(parameters) == hook_count and not obsolete:
        return "Add " + hooks + " to {{Article history}}."
    action = "Update recorded homepage appearances in {{Article history}}"
    return action + (f" and add {hooks}." if hook_count else ".")


def _banners_reordered(record: dict) -> bool:
    """Detect relative reordering or moves above the archive.

    Returns:
        Whether the projected layout moves an existing banner.
    """
    if "banner_order" not in record:
        return False
    positions = [span["start"] for span in record["banner_order"]]
    archive = record.get("archive_start")
    history = record["history_template"]
    if history is not None:
        positions.insert(record["history_order"], history["start"])
    moves_above_archive = archive is not None and any(
        start > archive for start in positions
    )
    legacy = _legacy_templates(record)
    if history is None and legacy:
        first_notice = min(span["start"] for span in legacy)
        positions.insert(record["history_order"], first_notice)
    return moves_above_archive or any(
        left > right for left, right in pairwise(positions)
    )


def _legacy_templates(record: dict) -> list[dict]:
    """Return the exact verified DYK and ITN spans to remove."""
    return [
        *record["legacy_dyk_templates"],
        *record.get("legacy_itn_templates", []),
    ]


def render_section0_repair(record: dict) -> str:
    """Apply a prepared parameter plan to the exact checked header.

    Args:
        record: Validated source header, literal template spans and
            parameter updates prepared by the acquisition owner.

    Returns:
        Complete replacement section zero, preserving unrelated source.

    Raises:
        ValueError: Input proof is invalid or the result is oversized.
    """
    if not valid_repair_input(record):
        message = "Section-zero repair requires valid checked source facts."
        raise ValueError(message)
    if not (
        record["parameters"]
        or record["obsolete_parameters"]
        or _legacy_templates(record)
    ):
        return _apply_banner_edits(
            record["original_text"],
            record["banner_parameter_edits"],
        )
    history = record["history_template"]
    template = _history_template(history["text"] if history else None)
    for name in record["obsolete_parameters"]:
        if template.has(name):
            template.remove(name)
    for name, value in record["parameters"].items():
        template.add(
            name,
            format_history_parameter(name, value),
            preserve_spacing=True,
        )
    replacement = _block_history(template)
    if "banner_order" in record:
        result = _ordered_header(record, replacement)
    else:
        result = _legacy_header(record, replacement)
    if len(result.encode()) > MAX_REPAIR_TEXT_BYTES:
        message = "The proposed section-zero repair exceeds its size bound."
        raise ValueError(message)
    return result


def _legacy_header(record: dict, replacement: str) -> str:
    """Project saved plans prepared before ranked banner slots existed.

    Returns:
        The corrected lead using its retained insertion boundary.
    """
    original = record["original_text"]
    history = record["history_template"]
    insertion = record.get(
        "history_insertion",
        history["start"] if history else 0,
    )
    result, insertion = _remove_templates(
        original,
        [
            *_legacy_templates(record),
            *([history] if history else []),
        ],
        insertion,
    )
    return _join_history(
        result[:insertion],
        replacement,
        result[insertion:],
        trailing_newline=original.endswith("\n"),
    )


def _ordered_header(record: dict, replacement: str) -> str:  # ruff: ignore[too-many-locals] - Keep source offsets and target slots together.
    """Reorder prepared slots and compact adjacent banner separators.

    Args:
        record: Validated literal banner spans in guideline order.
        replacement: Complete updated Article history template.

    Returns:
        The lead with sorted banners and unknown nodes intact.
    """
    original = record["original_text"]
    slots = [*record["banner_order"]]
    history = record["history_template"]
    if history is not None:
        slots.append(history)
    else:
        insertion = record.get("history_insertion", 0)
        slots.append({"start": insertion, "end": insertion})
    slots.sort(key=itemgetter("start", "end"))
    moved = []
    if (archive_start := record.get("archive_start")) is not None:
        header = [slot for slot in slots if slot["start"] <= archive_start]
        moved = slots[len(header) :]
        boundary = header[-1]["end"] if header else record["history_insertion"]
        slots = [
            *header,
            *({"start": boundary, "end": boundary} for _ in moved),
        ]
    intervals = _template_intervals(
        original,
        [*_legacy_templates(record), *moved],
    )
    result = original
    for start, end in reversed(intervals):
        result = result[:start] + result[end:]
    # Checked source forbids NUL, preventing literal marker collisions.
    marker = "\0article-history\0"
    edits = record.get("banner_parameter_edits", [])
    targets = [
        _apply_banner_edits(
            span["text"],
            [
                edit
                for edit in edits
                if span["start"]
                <= edit["span"]["start"]
                < edit["span"]["end"]
                <= span["end"]
            ],
            origin=span["start"],
        )
        for span in record["banner_order"]
    ]
    targets = [
        _BANNER_START + target + _BANNER_END
        if target.startswith("{{")
        else target
        for target in targets
    ]
    targets.insert(record["history_order"], marker)
    for slot, target in reversed(list(zip(slots, targets, strict=True))):
        start = _mapped_offset(slot["start"], intervals)
        end = _mapped_offset(slot["end"], intervals)
        inserted = target
        if start == end:
            before = "\n" if start and result[start - 1] != "\n" else ""
            after = "\n" if end < len(result) and result[end] != "\n" else ""
            inserted = before + target + after
        result = result[:start] + inserted + result[end:]
    before, after = result.split(marker)
    result = _join_history(
        before,
        replacement,
        after,
        trailing_newline=original.endswith("\n"),
    )
    return (
        _BANNER_GAP
        .sub(lambda match: match[1] or "\n", result)
        .replace(_BANNER_START, "")
        .replace(_BANNER_END, "")
    )


def _apply_banner_edits(
    text: str,
    edits: list[dict],
    *,
    origin: int = 0,
) -> str:
    """Apply exact parameter changes within one retained source span.

    Returns:
        Source text with the prepared edits applied.
    """
    for edit in reversed(edits):
        span = edit["span"]
        start = span["start"] - origin
        end = span["end"] - origin
        text = text[:start] + edit["replacement"] + text[end:]
    return text


def _join_history(
    before: str,
    replacement: str,
    after: str,
    *,
    trailing_newline: bool,
) -> str:
    """Remove boundary blank lines without trimming nonblank source.

    Returns:
        One newline around history while preserving significant prose
        indentation and trailing spaces on neighboring content lines.
    """
    before_end = len(before.rstrip(" \t\r\n"))
    gap = before[before_end:]
    breaks = [gap.find(character) for character in "\r\n" if character in gap]
    if breaks:
        before = before[: before_end + min(breaks)]
    gap = after[: len(after) - len(after.lstrip(" \t\r\n"))]
    after_start = max(gap.rfind("\r"), gap.rfind("\n")) + 1
    after = after[after_start:]
    if not before.strip(" \t\r\n"):
        before = ""
    if not after.strip(" \t\r\n"):
        after = ""
    return (
        (before + "\n" if before else "")
        + replacement
        + ("\n" + after if after else "\n" if trailing_newline else "")
    )


def _block_history(template: Template) -> str:
    """Render aligned explicit parameters and preserve value content.

    Named values discard only surrounding formatting whitespace, which
    MediaWiki already trims. Nested markup, comments and internal line
    breaks retain their source. Skip empty positional arguments when
    rendering so later arguments keep their original numbers.

    Args:
        template: Detached literal call with prepared parameter changes.

    Returns:
        A block template with one parameter per line and no added gaps.

    Raises:
        ValueError: An implicit parameter has significant whitespace.
    """
    parameters = []
    for parameter in template.params:
        value = str(parameter.value)
        stripped = value.strip()
        if not parameter.showkey:
            if not stripped:
                continue
            if value != stripped:
                message = "Cannot reformat significant positional whitespace."
                raise ValueError(message)
        parameters.append((str(parameter.name).strip(), stripped))
    width = max((len(name) for name, _value in parameters), default=0)
    return "\n".join([
        "{{" + str(template.name).strip(),
        *(f"| {name:<{width}} = {value}" for name, value in parameters),
        "}}",
    ])


def _remove_templates(
    original: str,
    spans: list[dict],
    insertion: int,
) -> tuple[str, int]:
    """Remove exact targets and their otherwise empty source lines.

    Args:
        original: Complete checked leading section.
        spans: Nonoverlapping literal targets from the prepared plan.
        insertion: Original boundary selected for Article history.

    Returns:
        Remaining source and the corresponding insertion boundary,
        including boundaries within a removed line's indentation.
    """
    intervals = _template_intervals(original, spans)
    remaining = original
    for start, end in reversed(intervals):
        remaining = remaining[:start] + remaining[end:]
    return remaining, _mapped_offset(insertion, intervals)


def _template_intervals(
    original: str,
    spans: list[dict],
) -> list[tuple[int, int]]:
    """Include otherwise empty target lines in merged removal spans.

    Returns:
        Sorted, nonoverlapping source intervals safe to remove.
    """
    intervals = []
    for span in spans:
        start, end = span["start"], span["end"]
        line_start = original.rfind("\n", 0, start) + 1
        line_end = original.find("\n", end)
        line_end = len(original) if line_end < 0 else line_end
        if not original[line_start:start].strip(" \t\r") and not original[
            end:line_end
        ].strip(" \t\r"):
            start, end = line_start, min(line_end + 1, len(original))
        intervals.append((start, end))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _mapped_offset(offset: int, intervals: list[tuple[int, int]]) -> int:
    """Map a source boundary after removing the supplied intervals.

    Returns:
        The corresponding boundary in the remaining source.
    """
    return offset - sum(
        min(max(offset - start, 0), end - start) for start, end in intervals
    )


def _history_template(text: str | None) -> Template:
    """Build the supplied literal call or a canonical new destination.

    Returns:
        A detached template ready for prepared parameter changes.

    Raises:
        ValueError: The supplied span is not exactly one template call.
    """
    if text is None:
        return Template("Article history\n")
    code = mwparserfromhell.parse(text)
    if len(code.nodes) != 1 or not isinstance(code.nodes[0], Template):
        message = "The checked history span is not a literal template call."
        raise ValueError(message)
    return code.nodes[0]
