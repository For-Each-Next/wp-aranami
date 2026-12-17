"""Check saved corrections and prepare native editor handoffs."""

from __future__ import annotations

import re
from base64 import b64encode
from gzip import compress
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlencode, urlsplit

import polars as pl

from shared.support.dates import parse_iso_date
from shared.support.files import encode_json
from shared.support.timestamps import parse_utc_timestamp
lazy from updater.edit_summary import EditSummary

if TYPE_CHECKING:
    from collections.abc import Iterable

    from data.caching.repair_metadata import RepairMetadata
    from webservice.presentation import Interface

_LIST_REVIEWS = {
    ("FA", "add"): ("fac", None, "passed", "FAC"),
    ("FA", "remove"): ("fac", "far", "failed", "FAR"),
    ("FL", "add"): ("flc", None, "passed", "FLC"),
    ("FL", "remove"): ("flc", "flrc", "failed", "FLR"),
    ("GA", "add"): ("gan", None, "passed", "GAN"),
    ("GA", "remove"): ("gan", "gar", "failed", "GAR"),
}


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
                repair["edit_summary"], userscript=True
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
    return editor_link(
        repair_payload(repair),
        interface.text("consistency.review_diff"),
    )


def _review_target(url: object) -> str | None:
    """Read a revision-pinned section as a wiki link target.

    Returns:
        The saved local target if it can be written as a wikilink.
    """
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    target = re.fullmatch(
        r"/wiki/(Special:PermanentLink/[1-9][0-9]{0,19})",
        unquote(parts.path),
    )
    anchor = unquote(parts.fragment)
    if (
        (parts.scheme, parts.netloc) != ("https", "zh.wikipedia.org")
        or parts.query
        or target is None
        or anchor.strip().casefold() in {"", "top"}
        or re.search(r"[#<>\[\]{}|\x00-\x1f\x7f]", anchor)
    ):
        return None
    return f"{target[1]}#{anchor}"


def project_list_review(finding: dict, reviews: Iterable[dict]) -> str | None:
    """Match a signed promotion or removal within a finding's scope.

    Returns:
        One wikilink for the latest unambiguous matching decision.
    """
    plan = finding.get("list_repair")
    if plan is None:
        return None
    operation = plan["operation"]
    rule = _LIST_REVIEWS.get((plan["grade"], operation))
    observed = parse_utc_timestamp(finding["observed_at"])
    if rule is None or observed is None:
        return None
    entry = parse_iso_date(plan["date"])
    kind, activity, outcome, label = rule
    matches = []
    for review in reviews:
        if (
            review.get("title") != finding["title"]
            or review.get("review_type") != kind
            or review.get("activity_kind") != activity
            or review.get("result") != outcome
        ):
            continue
        closed = parse_utc_timestamp(review.get("closed_at"))
        if (
            closed is None
            or closed > observed
            or (
                entry is not None
                and (
                    closed.date() <= entry
                    if operation == "remove"
                    else closed.date() != entry
                )
            )
        ):
            continue
        if target := _review_target(review.get("source_url")):
            matches.append((closed, target))
    if not matches:
        return None
    latest = max(time for time, _ in matches)
    links = {target for time, target in matches if time == latest}
    return f"[[{links.pop()}|{label}]]" if len(links) == 1 else None


def _project_list_summary(finding: dict, plan: dict) -> str:
    """Describe the change and link its confirmed decision when it fits.

    Returns:
        An attributed summary with whole article and review links.
    """
    article = f"[[{finding['title']}]]"
    listed = f"[[{plan['listed_title']}]]"
    short = f"[[Special:Redirect/page/{finding['page_id']}]]"
    body, fallback = {
        "add": (f"+{article}", f"+{short}"),
        "remove": (f"-{listed}", f"-{short}"),
        "redirect": (f"{listed} → {article}", f"→ {short}"),
    }[plan["operation"]]
    if review := finding.get("list_review"):
        for title in (body, fallback):
            reviewed = f"{title} ({review})"
            summary = EditSummary.with_attribution(reviewed, userscript=True)
            if summary.startswith(reviewed):
                return summary
    summary = EditSummary.with_attribution(body, userscript=True)
    return (
        summary
        if summary.startswith(body)
        else EditSummary.with_attribution(fallback, userscript=True)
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
        **editor_link(
            {"schema": 2, "action": action},
            interface.text(f"consistency.repair.list_{plan['operation']}"),
        ),
        "edit_summary": action["edit_summary"],
    }


def editor_link(packet: dict, label: str) -> dict:
    """Build a native editor handoff for a trusted local action.

    Returns:
        The editor URL, action label and compressed browser packet.
    """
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
