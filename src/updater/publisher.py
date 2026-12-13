"""Save prepared wiki output after checking its original text."""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

import pywikibot

from data.publication import ProposedEdit, PublicationOutcome
from shared.support.activity import report_activity

if TYPE_CHECKING:
    from collections.abc import Sequence

_LOGGER = logging.getLogger(__name__)


def can_confirm_unchanged(edit: ProposedEdit) -> bool:
    """Check whether unchanged text has an exact destination revision.

    Returns:
        Whether live revision metadata can confirm the proposal.
    """
    return (
        type(edit.original_revision) is int
        and edit.original_revision > 0
        and edit.text == edit.original_text
    )


def _unchanged(edit: ProposedEdit, revision: int | None) -> PublicationOutcome:
    """Report a confirmed no-op with its observed revision.

    Returns:
        Verified unchanged publication outcome.
    """
    _LOGGER.info(
        "No changes needed for %s on %s.",
        edit.title,
        edit.site.dbName(),
    )
    return PublicationOutcome(
        "unchanged",
        revision if type(revision) is int and revision > 0 else None,
    )


def _matches_revision(page: pywikibot.Page, edit: ProposedEdit) -> bool:
    """Match the current revision's public digest to the proposal.

    Returns:
        Whether the current normal page contains the proposed text.
    """
    if (
        not page.exists()
        or page.latest_revision_id != edit.original_revision
        or page.isRedirectPage()
    ):
        return False
    revision = page.get_revision(edit.original_revision)
    if revision.get("revid") != edit.original_revision:
        return False
    main = (revision.get("slots") or {}).get("main", {})
    if any(
        flag in layer
        for layer in (revision, main)
        for flag in ("texthidden", "sha1hidden", "suppressed")
    ):
        return False
    digest = hashlib.sha1(
        edit.text.encode(),
        usedforsecurity=False,
    ).hexdigest()
    return revision.get("sha1") == digest


def confirm_unchanged(
    edits: Sequence[ProposedEdit],
) -> dict[str, PublicationOutcome]:
    """Check current revisions together after retaining the proposals.

    Args:
        edits: Proposals for one attempt on the same wiki.

    Returns:
        Independently verified unchanged results by destination title.
        Other proposals require the full destination check.
    """
    selected = [edit for edit in edits if can_confirm_unchanged(edit)]
    if not selected:
        return {}
    site = selected[0].site
    pages = {
        pywikibot.Page(site, edit.title): edit
        for edit in selected
        if edit.site == site
    }
    titles = [edit.title for edit in pages.values()]
    report_activity(
        "mediawiki",
        "page_revision",
        wiki=site.dbName(),
        target=", ".join(titles),
        references=[("page", title) for title in titles],
        kind="checking",
    )
    confirmed = {}
    try:
        for page in site.preloadpages(pages, groupsize=50, content=False):
            edit = pages[page]
            if _matches_revision(page, edit):
                confirmed[edit.title] = _unchanged(
                    edit,
                    edit.original_revision,
                )
    except OSError, KeyError, ValueError, pywikibot.exceptions.Error:
        _LOGGER.warning(
            "Could not verify all destination revisions.",
            exc_info=True,
        )
    return confirmed


def save_edit(
    edit: ProposedEdit,
    *,
    check_revision: bool = True,
) -> PublicationOutcome:
    """Save a proposal after checking its original wiki content.

    Args:
        edit: Complete proposal, durably stored when structured.
        check_revision: Allow a metadata check for unchanged text.

    Returns:
        Confirmed ``saved`` or ``unchanged`` publication outcome.

    Raises:
        RuntimeError: Destination changed or revision is unconfirmed.
    """
    if check_revision and (
        outcome := confirm_unchanged((edit,)).get(edit.title)
    ):
        return outcome
    report_activity(
        "mediawiki",
        "page_text",
        wiki=edit.site.dbName(),
        target=edit.title,
        references=(("page", edit.title),),
        kind="checking",
    )
    page = pywikibot.Page(edit.site, edit.title)
    missing = False
    try:
        current = page.get(force=True)
    except pywikibot.exceptions.NoPageError:
        current = ""
        revision = None
        missing = True
    else:
        revision = page.latest_revision_id
    if current == edit.text:
        return _unchanged(edit, revision)
    if edit.original_text is not None and current != edit.original_text:
        msg = f"Page changed during report construction: {edit.title}."
        raise RuntimeError(msg)
    if missing:
        guard = {"createonly": True}
    elif type(revision) is int and revision > 0:
        guard = {"baserevid": revision, "nocreate": True, "recreate": False}
    else:
        msg = f"Could not establish a base revision for {edit.title}."
        raise RuntimeError(msg)
    _LOGGER.info(
        "Updating %s on %s: %s",
        edit.title,
        edit.site.dbName(),
        edit.summary,
    )
    page.text = edit.text
    report_activity(
        "mediawiki",
        "page_text",
        wiki=edit.site.dbName(),
        target=edit.title,
        references=(("page", edit.title),),
        kind="saving",
    )
    page.save(summary=edit.summary, **guard)
    saved_revision = page.latest_revision_id
    if (
        type(saved_revision) is not int
        or saved_revision <= 0
        or saved_revision == revision
    ):
        msg = f"Wiki did not confirm a new revision for {edit.title}."
        raise RuntimeError(msg)
    _LOGGER.info("Saved %s on %s.", edit.title, edit.site.dbName())
    return PublicationOutcome("saved", saved_revision)
