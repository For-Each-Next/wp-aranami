"""Check saved corrections and prepare native editor handoffs."""

from __future__ import annotations

from base64 import b64encode
from gzip import compress
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import polars as pl

from shared.support.files import encode_json
lazy from updater.edit_summary import EditSummary

if TYPE_CHECKING:
    from data.caching.repair_metadata import RepairMetadata
    from webservice.presentation import Interface


def repair_is_retired(
    repair: dict,
    heads: dict[int, tuple[int, bool | None]],
) -> bool:
    """Retire plans whose observed talk-page base changed or was hidden.

    Returns:
        Whether the saved plan's exact base is known to be unusable.
    """
    current = heads.get(repair["talk_page_id"])
    if current is None:
        return False
    revision, visible = current
    return revision != repair["revision_id"] or visible is False


def observed_repair_heads(
    revisions: RepairMetadata,
    page_ids: frozenset[int] | None = None,
) -> dict[int, tuple[int, bool | None]]:
    """Read the validated compact current-talk observations.

    Args:
        revisions: Archive supplying the saved talk observations.
        page_ids: Repair owners to retain, or all observed pages.

    Returns:
        Saved heads and visibility keyed by talk-page ID.
    """
    frame = revisions.talks.observed_talk_heads()
    if page_ids is not None:
        frame = frame.filter(pl.col("page_id").is_in(list(page_ids)))
    rows = frame.unique("page_id", keep="none").iter_rows()
    return {
        page_id: (revision, visible)
        for page_id, revision, visible in rows
        if page_id is not None
        and page_id > 0
        and revision is not None
        and revision >= 0
    }


def repair_source_unavailable(repair: dict, revisions: RepairMetadata) -> bool:
    """Recognize an exact owner mismatch or saved restriction.

    Returns:
        Whether a proposal must withhold its source text.
    """
    return revisions.unavailable(repair["revision_id"], repair["talk_page_id"])


def repair_is_current(repair: dict, revisions: RepairMetadata) -> bool:
    """Check a saved repair against later talk observations.

    Args:
        repair: One validated exact-revision proposal.
        revisions: Read-only revision metadata owned by this runtime.

    Returns:
        Whether the proposal is eligible for the native editor to check.
    """
    return not (
        repair_is_retired(repair, observed_repair_heads(revisions))
        or repair_source_unavailable(repair, revisions)
        or not revisions.current()
    )


def current_repair_actions(
    snapshot: dict | None,
    revisions: RepairMetadata,
) -> dict | None:
    """Withhold stale action links while retaining saved check findings.

    Args:
        snapshot: Validated dashboard or checks result envelope.
        revisions: Read-only revision metadata owned by this runtime.

    Returns:
        A snapshot with the same reports and its eligible action maps.
    """
    result = (snapshot or {}).get("consistency")
    inputs = (
        result.get("repair_inputs", {}) if isinstance(result, dict) else {}
    )
    if not inputs:
        return snapshot
    heads = observed_repair_heads(revisions)
    stale = {
        key
        for key, plan in inputs.items()
        if repair_is_retired(plan, heads)
        or repair_source_unavailable(plan, revisions)
    }
    if not revisions.current():
        stale = set(inputs)
    if not stale:
        return snapshot
    items = [
        {key: value for key, value in item.items() if key != "repair_id"}
        if item.get("repair_id") in stale
        else item
        for item in result["items"]
    ]
    return {
        **snapshot,
        "consistency": {
            **result,
            "items": items,
            "repair_inputs": {
                key: value for key, value in inputs.items() if key not in stale
            },
            "section0_repairs": {
                key: value
                for key, value in result.get("section0_repairs", {}).items()
                if key not in stale
            },
        },
    }


def repair_payload(repair: dict) -> dict:
    """Return the schema 2 action with current attribution."""
    return {
        "schema": 2,
        "action": {
            "type": "edit_section",
            "section": 0,
            **repair,
            "edit_summary": EditSummary.with_attribution(
                repair["edit_summary"],
            ),
        },
    }


def repair_link(repair: dict | None, interface: Interface) -> dict | None:
    """Prepare the editor destination and its local handoff packet.

    Args:
        repair: Complete validated saved correction, when ready.
        interface: Language for the review action.

    Returns:
        An action with complete source, or none without a repair.
    """
    if repair is None:
        return None
    return _editor_link(
        repair_payload(repair),
        interface.text("consistency.review_diff"),
    )


def _project_list_summary(finding: dict, plan: dict) -> str:
    """Name the operation and keep whole title links within the budget.

    Returns:
        An attributed summary using a stable page link for long titles.
    """
    article = finding["title"]
    listed = plan["listed_title"]
    verb, links = {
        "add": ("新增清單項目", f"[[{article}]]"),
        "remove": ("移除清單項目", f"[[{listed}]]"),
        "redirect": ("修正重定向", f"[[{listed}]] → [[{article}]]"),
    }[plan["operation"]]
    body = f"{verb} {links}"
    summary = EditSummary.with_attribution(body)
    if summary.startswith(body):
        return summary
    return EditSummary.with_attribution(
        f"{verb} [[Special:Redirect/page/{finding['page_id']}]]"
    )


def project_list_link(finding: dict, interface: Interface) -> dict:
    """Prepare one validated list-row change for the full editor.

    Returns:
        The editor action and its attributed summary for the dialog.
    """
    plan = finding["list_repair"]
    action = {
        **plan,
        "type": "edit_project_list",
        "id": finding["id"],
        "title": finding["checked_title"],
        "revision_id": finding["checked_revision"],
        "article": finding["title"],
        "edit_summary": _project_list_summary(finding, plan),
    }
    return {
        **_editor_link(
            {"schema": 2, "action": action},
            interface.text(f"consistency.repair.list_{plan['operation']}"),
        ),
        "edit_summary": action["edit_summary"],
    }


def _editor_link(packet: dict, label: str) -> dict:
    """Return the editor URL and compressed action for one button."""
    action = packet["action"]
    return {
        "url": "https://zh.wikipedia.org/w/index.php?"
        + urlencode({
            "title": action["title"].replace(" ", "_"),
            "aranami-action-id": action["id"],
            "useskin": "monobook",
            "safemode": "1",
            "action": "edit",
            **({"section": 0} if action["type"] == "edit_section" else {}),
        }),
        "label": label,
        "packet": b64encode(
            compress(encode_json(packet), compresslevel=1),
        ).decode("ascii"),
    }
