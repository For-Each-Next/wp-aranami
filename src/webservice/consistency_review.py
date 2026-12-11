"""Link saved corrections to the userscript's action lookup.

The Wikipedia source-editor URL carries the proposal digest and skin
settings. Tampermonkey verifies the saved action on that form.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlencode

import polars as pl

if TYPE_CHECKING:
    from data.revisions import RevisionStore
    from webservice.presentation import Interface


def repair_is_retired(
    repair: dict,
    heads: dict[int, tuple[int, bool | None]],
) -> bool:
    """Distinguish a newer head or restriction from missing coverage.

    Returns:
        Whether the saved plan's exact base is known to be unusable.
    """
    current = heads.get(repair["talk_page_id"])
    if current is None:
        return False
    revision, visible = current
    return (
        revision == 0
        or revision > repair["revision_id"]
        or (revision == repair["revision_id"] and visible is False)
    )


def observed_repair_heads(
    revisions: RevisionStore,
    page_ids: frozenset[int] | None = None,
) -> dict[int, tuple[int, bool | None]]:
    """Read the validated compact current-talk observations.

    Args:
        revisions: Archive supplying the saved talk observations.
        page_ids: Repair owners to retain, or all observed pages.

    Returns:
        Saved heads and visibility keyed by talk-page ID.
    """
    frame = revisions.observed_talk_heads()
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


def repair_source_unavailable(repair: dict, revisions: RevisionStore) -> bool:
    """Recognize an exact owner mismatch or saved restriction.

    Returns:
        Whether the archive has affirmative evidence against this base.
    """
    source = revisions.metadata(repair["revision_id"])
    return source is not None and (
        source["status"] == "unavailable"
        or source.get("page_id") not in {None, repair["talk_page_id"]}
    )


def repair_is_current(repair: dict, revisions: RevisionStore) -> bool:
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
    )


def current_repair_actions(
    snapshot: dict | None,
    revisions: RevisionStore,
    *,
    includes_source: bool = False,
) -> dict | None:
    """Withhold stale action links while retaining saved check findings.

    Args:
        snapshot: Validated dashboard or checks result envelope.
        revisions: Read-only revision metadata owned by this runtime.
        includes_source: Check exact restrictions for raw responses.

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
        or (includes_source and repair_source_unavailable(plan, revisions))
    }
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


def repair_link(repair: dict | None, interface: Interface) -> dict | None:
    """Link a ready correction directly to the guarded native editor.

    Args:
        repair: Complete validated saved correction, when ready.
        interface: Language for the review action.

    Returns:
        One diff link, or no action without complete saved code.
    """
    if repair is None:
        return None
    return {
        "url": "https://zh.wikipedia.org/w/index.php?"
        + urlencode({
            "title": repair["title"].replace(" ", "_"),
            "aranami-action-id": repair["id"],
            "useskin": "timeless",
            "safemode": "1",
            "action": "edit",
            "section": 0,
        }),
        "label": interface.text("consistency.repair.open_editor"),
    }
