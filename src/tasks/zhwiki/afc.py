"""Read current Chinese Wikipedia Articles for Creation submissions.

The local status and UTC timestamp fields follow Template:AFC submission
(93060854) and its submit form (54550997). The resubmission preload
(57437686) may leave the newest invocation below the older notices.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from ipaddress import ip_address
from typing import TYPE_CHECKING

import mwparserfromhell
from pywikibot.site import Namespace

from data.alert_metadata import AlertEvidence
from shared.support.templates import template_page
from tasks.zhwiki.alert_evidence import _local_page, _params
from tasks.zhwiki.article_milestones import explicit_account

if TYPE_CHECKING:
    from pywikibot import Page

_DRAFT_NAMESPACE = 118
_TEMPLATES = {"AFC submission", "AfC submission", "Afc submission"}
_STATUS_ORDER = {"t": 0, "": 1, "r": 2, "d": 3, "m": 3, "drv": 3}
_UNDATED = dt.datetime.min.replace(tzinfo=dt.UTC)


@dataclass(frozen=True, slots=True)
class _Submission:
    """One status and its own opening fields on the draft."""

    status: str
    started_at: dt.datetime | None
    nominator: str | None

    @property
    def order(self) -> tuple[dt.datetime, int]:
        """Order by submission time and then status."""
        return self.started_at or _UNDATED, _STATUS_ORDER[self.status]


def _opening_timestamp(value: str) -> dt.datetime | None:
    """Parse the 14-digit UTC submission timestamp.

    Returns:
        An exact UTC instant, or none for absent or invalid values.
    """
    if re.fullmatch(r"[0-9]{14}", value) is None:
        return None
    try:
        return dt.datetime.strptime(value, "%Y%m%d%H%M%S").replace(
            tzinfo=dt.UTC,
        )
    except ValueError:
        return None


def _submitter(value: str) -> str | None:
    """Read the original submission identity.

    Returns:
        A named account, a legacy IP editor, or none for invalid data.
    """
    try:
        ip_address(value)
    except ValueError:
        return explicit_account(value)
    return value


def parse_afc(page: Page, text: str) -> AlertEvidence | None:
    """Read the active submission on a draft or user page.

    Args:
        page: Local subject associated with the revision.
        text: Raw source at the checked revision.

    Returns:
        The waiting or reviewing submission and its opening evidence,
        or ``None`` when the notice cannot establish an active case.
    """
    if page.namespace() not in {Namespace.USER, _DRAFT_NAMESPACE}:
        return None
    submissions = []
    for template in mwparserfromhell.parse(text).filter_templates(
        recursive=False,
    ):
        raw_name = str(template.name).strip()
        name = (
            _local_page(raw_name, page)
            if raw_name.startswith(":")
            else template_page(raw_name, page.site)
        )
        if (
            name is None
            or name.site != page.site
            or name.namespace() != Namespace.TEMPLATE
            or name.title(with_ns=False) not in _TEMPLATES
        ):
            continue
        params = _params(template)
        status = str(params.get("1", "")).strip().casefold()
        if status not in _STATUS_ORDER or str(params.get("demo", "")).strip():
            continue
        submissions.append(
            _Submission(
                status,
                _opening_timestamp(str(params.get("ts", "")).strip()),
                _submitter(str(params.get("u", "")).strip()),
            )
        )
    current = max(submissions, key=lambda entry: entry.order, default=None)
    if current is None or current.status not in {"", "r"}:
        return None
    same_submission = {
        entry.nominator
        for entry in submissions
        if entry.order == current.order
    }
    return AlertEvidence(
        kind="afc",
        started_at=current.started_at,
        nominator=current.nominator if len(same_submission) == 1 else None,
    )
