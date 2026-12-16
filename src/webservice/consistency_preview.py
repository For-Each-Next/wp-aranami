"""Show checked talk-page proposals and project list changes."""

from __future__ import annotations

from difflib import SequenceMatcher
from itertools import islice, takewhile
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import mwparserfromhell
from mwparserfromhell.nodes import Template

from data.consistency import VIDEO_GAMES_BANNER
from shared.review_sources import QUALITY_LISTS
from webservice.consistency_review import project_list_link, repair_link

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from webservice.presentation import Interface, Record

_HISTORY = "Article history"
_WIKI_EDITOR = "https://zh.wikipedia.org/w/index.php?"
_MAX_COMPARED_LINES = 128
_MAX_CHANGES = 6
_MAX_EXCERPT_LINES = 10
_MAX_EXCERPT_CHARS = 900
_MAX_MANUAL_LINES = 28
_MAX_MANUAL_CHARS = 4096

type _LineChange = tuple[str, int, int, int, int]


def _paired_values(
    before: Template,
    after: Template,
) -> list[tuple[str, str | None, str | None]] | None:
    """Return changed parameters from an unambiguous pair."""
    current = _values(before)
    proposed = _values(after)
    if current is None or proposed is None:
        return None
    changes = []
    for name in sorted(current.keys() | proposed.keys()):
        old, new = current.get(name), proposed.get(name)
        if old != new:
            changes.append((name, old, new))
    return changes


def _values(template: Template) -> dict[str, str] | None:
    """Label whitespace-only slots as empty in the field comparison.

    Returns:
        Literal values by name, or none when keys are ambiguous.
    """
    values = {}
    for parameter in template.params:
        name = str(parameter.name).strip()
        if not name or name in values:
            return None
        value = str(parameter.value)
        values[name] = (
            value.strip() if parameter.showkey or value.isspace() else value
        )
    return values


def _history_templates(
    repair: Record,
    plan: Record,
) -> tuple[Template | None, Template] | None:
    """Find the verified history call in both saved proposal versions.

    Returns:
        The optional original call and single proposed top-level call.
        Banner-only repairs and ambiguous proposals have no preview.
    """
    before = None
    name = _HISTORY
    if original := plan.get("history_template"):
        nodes = mwparserfromhell.parse(original["text"]).nodes
        if len(nodes) != 1 or not isinstance(nodes[0], Template):
            return None
        before = nodes[0]
        name = str(before.name).strip()
    elif not any(
        plan.get(key)
        for key in (
            "parameters",
            "obsolete_parameters",
            "legacy_dyk_templates",
            "legacy_itn_templates",
        )
    ):
        return None
    proposed = mwparserfromhell.parse(repair["text"])
    matches = [
        template
        for template in proposed.filter_templates(recursive=False)
        if str(template.name).strip() == name
    ]
    return (before, matches[0]) if len(matches) == 1 else None


def _matching_lines(pairs: Iterable[tuple[str, str]]) -> int:
    """Measure a shared run without starting a diff search.

    Returns:
        The number of identical line pairs before the first change.
    """
    return sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], pairs))


def _source_changes(
    before: list[str], after: list[str]
) -> Iterator[_LineChange]:
    """Compare a bounded window of changed lines.

    Yields:
        One edit and its original and proposed line bounds.
    """
    start = _matching_lines(zip(before, after, strict=False))
    tail = _matching_lines(
        zip(
            islice(reversed(before), len(before) - start),
            islice(reversed(after), len(after) - start),
            strict=False,
        )
    )
    left, right = len(before) - tail, len(after) - tail
    if max(left, right) - start > _MAX_COMPARED_LINES:
        operation = (
            "replace"
            if left > start and right > start
            else ("delete" if left > start else "insert")
        )
        yield operation, start, left, start, right
        return
    for operation, first, last, new_first, new_last in SequenceMatcher(
        None,
        before[start:left],
        after[start:right],
        autojunk=False,
    ).get_opcodes():
        if operation != "equal":
            yield (
                operation,
                start + first,
                start + last,
                start + new_first,
                start + new_last,
            )


def _excerpt(value: str, *, lines: int, chars: int) -> str:
    """Bound a code fragment by both rows and characters.

    Returns:
        Literal text from the start of the fragment.
    """
    return "".join(value[:chars].splitlines(keepends=True)[:lines])


def _value_side(
    interface: Interface,
    label: str,
    value: str | None,
) -> Record:
    """Distinguish missing and empty parameters.

    Returns:
        One bounded side of a parameter change and its localized label.
    """
    excerpt = (
        _excerpt(value, lines=_MAX_EXCERPT_LINES, chars=_MAX_EXCERPT_CHARS)
        if value is not None
        else None
    )
    return {
        "label": interface.text(f"consistency.repair.{label}"),
        "code": excerpt,
        "empty": interface.text(
            "consistency.repair.absent"
            if value is None
            else "consistency.repair.blank",
        ),
        "shortened": excerpt != value,
    }


def _line_side(
    interface: Interface,
    label: str,
    lines: list[str],
    start: int,
    end: int,
) -> Record:
    """Describe literal lines in one version of the template.

    Returns:
        A source excerpt and its line position within the template.
    """
    name = interface.text(f"consistency.repair.{label}")
    if start == end:
        return {
            "label": name,
            "empty": interface.text("consistency.repair.no_lines"),
        }
    location = interface.text(
        "consistency.repair.line_one"
        if start + 1 == end
        else "consistency.repair.line_range",
        start=start + 1,
        end=end,
    )
    shown = min(end, start + _MAX_EXCERPT_LINES)
    text = "".join(lines[start:shown])
    return {
        "label": f"{name} · {location}",
        "code": text[:_MAX_EXCERPT_CHARS],
        "shortened": shown < end or len(text) > _MAX_EXCERPT_CHARS,
    }


def _changes(
    before: Template | None,
    after: Template,
    interface: Interface,
) -> Iterator[Record]:
    """Yield changed fields or literal lines within Article history."""
    fields = _paired_values(before, after) if before is not None else None
    if fields is not None:
        for field, old, new in fields:
            operation = (
                "insert"
                if old is None
                else "delete"
                if new is None
                else "replace"
            )
            yield {
                "label": interface.text(
                    f"consistency.repair.{operation}_field", field=field
                ),
                "before": _value_side(interface, "before", old),
                "after": _value_side(interface, "after", new),
            }
        return
    old_lines = str(before).splitlines(keepends=True) if before else []
    new_lines = str(after).splitlines(keepends=True)
    for op, first, last, new_first, new_last in _source_changes(
        old_lines, new_lines
    ):
        yield {
            "label": interface.text(f"consistency.repair.{op}_lines"),
            "before": _line_side(interface, "before", old_lines, first, last),
            "after": _line_side(
                interface, "after", new_lines, new_first, new_last
            ),
        }


def _template_names(
    findings: list[Record], plan: Record, interface: Interface
) -> str:
    """Identify the templates affected by a proposal.

    Returns:
        A localized target name or list of target names.
    """
    kinds = {finding["kind"] for finding in findings}
    history = "homepage_history" in kinds
    banner = "banner_parameters" in kinds or bool(
        plan.get("banner_parameter_edits")
    )
    if history and banner:
        return interface.text("consistency.repair.both_templates")
    return _HISTORY if history else VIDEO_GAMES_BANNER


def _manual_edit(title: str) -> str | None:
    """Link an observed discussion title to the source editor.

    Returns:
        A section-zero editor link for a literal talk-page title.
    """
    namespace, _, subject = title.partition(":")
    if namespace not in {"Talk", "讨论", "討論"} or not subject.strip():
        return None
    return _WIKI_EDITOR + urlencode({
        "title": title.replace(" ", "_"),
        "action": "submit",
        "section": 0,
    })


def project_list_preview(
    finding: Record, detail: Record, interface: Interface
) -> Record | None:
    """Describe the checked list and choices needed for an addition.

    Returns:
        A full-page editor link for a known list, with a script action
        only when the collector retained an exact proposal for this row.
    """
    title = finding["checked_title"]
    if title not in QUALITY_LISTS.values():
        return None
    plan = finding.get("list_repair")
    return {
        "summary": detail["description"],
        "heading": interface.text(
            "consistency.repair.ready"
            if plan
            else "consistency.repair.unavailable"
        ),
        "description": interface.text(
            "consistency.repair.list_description", title=title
        ),
        "manual_url": _WIKI_EDITOR
        + urlencode({
            "title": title.replace(" ", "_"),
            "action": "edit",
        }),
        "action": project_list_link(finding, interface) if plan else None,
        "list_plan": plan,
        "needs_date": bool(
            plan and plan["operation"] == "add" and plan["date"] is None
        ),
    }


def repair_preview(
    findings: list[Record],
    detail: Record,
    interface: Interface,
) -> Record:
    """Project bounded source excerpts for one repair card.

    Args:
        findings: Checked history and banner evidence.
        detail: Localized finding with an optional manual code excerpt.
        interface: Language of the displayed result.

    Returns:
        Edit location, eligibility, bounded snippets and review links.
    """
    selected = max(
        (item for item in findings if item.get("review_repair")),
        key=lambda item: item["review_repair"]["revision_id"],
        default=findings[0],
    )
    repair = selected.get("review_repair")
    plan = selected.get("repair_input") or {}
    code = detail.get("code", "")
    state = "unavailable"
    changes = []
    if repair:
        state = "ready"
        if templates := _history_templates(repair, plan):
            changes = list(
                islice(_changes(*templates, interface), _MAX_CHANGES + 1)
            )
    elif any(item.get("repair_expired") for item in findings):
        state = "expired"
    elif code:
        state = "manual"
    legacy = [
        name
        for key, name in (
            ("legacy_dyk_templates", "{{DYKtalk}}"),
            ("legacy_itn_templates", "{{ITNtalk}}"),
        )
        if plan.get(key)
    ]
    description = state
    if state == "manual" and detail.get("history_present") is False:
        description = "manual_add"
    elif state == "ready" and legacy:
        description = "ready_migration"
    manual_code = _excerpt(
        code, lines=_MAX_MANUAL_LINES, chars=_MAX_MANUAL_CHARS
    )
    if code:
        detail["code"] = manual_code
    shortened = len(changes) > _MAX_CHANGES or any(
        side.get("shortened")
        for change in changes
        for side in (change["before"], change["after"])
    )
    separator = " and " if interface.locale == "en" else "、"
    return {
        "action": repair_link(repair, interface),
        "summary": interface.text(
            "consistency.repair.migrate_summary",
            source=separator.join(legacy),
            target="{{Article history}}",
        )
        if legacy
        else detail["description"],
        "heading": interface.text(f"consistency.repair.{state}"),
        "description": interface.text(
            f"consistency.repair.{description}_description",
            template=_template_names(findings, plan, interface),
        ),
        "changes": changes[:_MAX_CHANGES],
        "detail_url": "/checks/?"
        + urlencode({"repair": repair["id"], "lang": interface.locale})
        if shortened and repair
        else None,
        "manual_url": _manual_edit(selected["checked_title"]),
        "manual_shortened": manual_code != code,
    }


def complete_repair_view(
    repair: Record,
    plan: Record,
    interface: Interface,
) -> Record:
    """Show the selected proposal's complete Article history comparison.

    Returns:
        Literal template versions when different and the editor links.
    """
    versions = []
    if templates := _history_templates(repair, plan):
        before, after = templates
        old = str(before) if before is not None else ""
        new = str(after)
        if old != new:
            versions = [
                {
                    "label": interface.text(f"consistency.repair.{label}"),
                    "code": code,
                }
                for label, code in (("before", old), ("after", new))
            ]
    return {
        "title": repair["title"],
        "action": repair_link(repair, interface),
        "manual_url": _manual_edit(repair["title"]),
        "versions": versions,
    }
