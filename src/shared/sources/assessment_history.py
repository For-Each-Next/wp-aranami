"""Read bounded exact talk history for requested assessment inference.

High-level Pywikibot owns API parameters. Each call follows a bounded
chain of exact parent IDs and caps individual source bodies. Same-second
edits remain visible without timestamp cursor gaps.
"""

# Source, SDK and storage contract errors propagate through helpers.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

import polars as pl
import pywikibot

from shared.sources.quarry.assessment import talk_revision_rows
from shared.sources.revisions import read_revision_contents
from shared.support.activity import report_activity

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from pywikibot.site import BaseSite


MAX_REVISIONS = 50
_REQUEST_INTERVAL = 0.2
_MAX_TEXT_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class HistoricalRevision:
    """Carry exact revision identity and nullable content."""

    revision_id: int
    parent_id: int
    timestamp: dt.datetime
    text: str | None


@dataclass(slots=True)
class HistoryBudget:
    """Admit and pace all inference reads in one bounded source pass.

    Attributes:
        deadline: Monotonic admission deadline, or none for a direct
            read.
        should_yield: Optional foreground priority or cancellation
            callback.
        previous_attempt: Monotonic start of the last admitted source
            read.
    """

    deadline: float | None = None
    should_yield: Callable[[], bool] | None = None
    previous_attempt: float = 0

    def admit(self) -> bool:
        """Pace and admit a read while this pass stays active.

        Returns:
            Whether a new high-level source read may begin.
        """
        if self._stopped():
            return False
        time.sleep(
            max(
                0,
                self.previous_attempt + _REQUEST_INTERVAL - time.monotonic(),
            ),
        )
        if self._stopped():
            return False
        self.previous_attempt = time.monotonic()
        return True

    def _stopped(self) -> bool:
        """Check deadline and source-owner cancellation without waiting.

        Returns:
            Whether the next request must defer to another pass.
        """
        return (
            self.deadline is not None and time.monotonic() >= self.deadline
        ) or (self.should_yield is not None and self.should_yield())


class AssessmentCohortChangedError(ValueError):
    """Signal a source talk newer than the requested cohort."""


def read_talk_revision_batches(  # ruff: ignore[too-many-arguments] - Explicit bounds and range observations.
    site: BaseSite,
    starts: Mapping[int, int],
    *,
    budget: HistoryBudget,
    stops: Mapping[int, int | None] | None = None,
    active: Callable[[int], bool] | None = None,
    missing: set[int] | None = None,
) -> Iterator[list[tuple[int, HistoricalRevision]]]:
    """Read immutable talk predecessors in mixed fifty-content batches.

    Args:
        site: Wiki supplying source metadata and exact contents.
        starts: Talk page IDs and inclusive unparsed resume revisions.
        budget: Shared pacing, deadline and foreground priority guard.
        stops: Optional excluded retained boundary per talk.
        active: Optional current owner-admission predicate, rechecked
            before every content batch to avoid already completed scans.
        missing: Optional destination for talk IDs whose queried ranges
            have no revision metadata. Deferred or failed SQL adds none.

    Yields:
        At most fifty exact owner/revision pairs per content request.
        Hidden source stays unknown without falling back to cached text.

    Raises:
        ValueError: Returned contents disagree with selected metadata.
    """
    if not starts or not budget.admit():
        return
    rows = (
        talk_revision_rows(site, starts, limit=50, stops=stops)
        .with_columns(
            pl.int_range(pl.len()).over("page_id").alias("_position"),
            pl
            .col("page_id")
            .replace_strict({page: index for index, page in enumerate(starts)})
            .alias("_priority"),
        )
        .sort("_position", "_priority")
    )
    if missing is not None:
        eligible = {
            page
            for page, start in starts.items()
            if start > ((stops or {}).get(page) or 0)
        }
        missing.update(eligible.difference(rows["page_id"]))
    selected = (
        row
        for row in rows.iter_rows(named=True)
        if active is None or active(row["page_id"])
    )
    for batch in batched(selected, 50, strict=False):
        if not budget.admit():
            break
        contents = read_revision_contents(
            site,
            [row["revision_id"] for row in batch if row["text_visible"]],
        )
        result = []
        for row in batch:
            content = contents.get(row["revision_id"])
            if content is not None and (
                content.page_id != row["page_id"]
                or content.timestamp != row["timestamp"]
            ):
                message = "Talk content differs from selected SQL metadata."
                raise ValueError(message)
            text = content.text if content is not None else None
            if text is not None and len(text.encode()) > _MAX_TEXT_BYTES:
                text = None
            result.append((
                row["page_id"],
                HistoricalRevision(
                    row["revision_id"],
                    row["parent_id"],
                    row["timestamp"],
                    text,
                ),
            ))
        yield result


def _restriction_flags(revision: object) -> tuple[str, ...]:
    """Find explicit restriction flags without guessing from absence.

    Returns:
        Exact restriction flag names positively supplied by the API.
    """
    slots = revision.get("slots") or {}
    main = slots.get("main", {}) if isinstance(slots, dict) else {}
    return tuple(
        f"{layer}.{flag}"
        for layer, record in (("revision", revision), ("main", main))
        for flag in ("texthidden", "sha1hidden")
        if flag in record
        and (
            record[flag] is True
            or (isinstance(record[flag], str) and not record[flag])
        )
    )


def _revision_text(revision: object) -> str | None:
    """Read visible exact wikitext without template expansion.

    Returns:
        Source text, or none for inaccessible or unsupported content.
    """
    if (
        _restriction_flags(revision)
        or revision.get("contentmodel") != "wikitext"
    ):
        return None
    return revision.get("text")


def _selected_page(
    site: BaseSite,
    page_id: int,
    title: str,
    selected_revision: int,
) -> pywikibot.Page:
    """Check the selected talk identity without fetching its body.

    Returns:
        High-level page matching the exact requested cohort.

    Raises:
        ValueError: The title belongs to another talk page.
        AssessmentCohortChangedError: The current revision has changed.
    """
    report_activity(
        "mediawiki",
        "assessment_history",
        wiki=site.dbName(),
        target=title,
        references=[("page_id", page_id)],
    )
    page = pywikibot.Page(site, title)
    latest = next(iter(page.revisions(content=False, total=1)), None)
    if page.pageid != page_id:
        message = "Assessment history belongs to another talk-page ID."
        raise ValueError(message)
    if latest is None or latest.revid != selected_revision:
        message = "Latest talk revision differs from the selected cohort."
        raise AssessmentCohortChangedError(message)
    return page


def read_talk_revisions(  # ruff: ignore[too-many-arguments,complex-structure] - Validate exact identities and one bounded SDK batch together.
    site: BaseSite,
    *,
    page_id: int,
    title: str,
    selected_revision: int,
    start_revision: int | None = None,
    limit: int = 5,
    budget: HistoryBudget | None = None,
    stop_revision: int | None = None,
) -> tuple[HistoricalRevision, ...]:
    """Read a bounded exact-parent chain for an unchanged selected talk.

    Args:
        site: Existing read-only wiki client.
        page_id: Exact talk-page identity supplying evidence.
        title: Observed canonical talk title, checked against its ID.
        selected_revision: Latest talk revision required by the cohort.
        start_revision: Exact next parent to resume, or none for latest.
        limit: Maximum exact revision content reads in this batch.
        budget: Shared admission deadline, pacing and yield policy.
        stop_revision: Cached boundary excluded from the content batch.

    Returns:
        Exact newest-first revisions with inaccessible text left
        unknown.

    Raises:
        ValueError: Bounds, ownership, or returned metadata is invalid.
        AssessmentCohortChangedError: Current talk has a newer revision.
    """
    identifiers = (
        page_id,
        selected_revision,
        start_revision or selected_revision,
    )
    if stop_revision is not None:
        identifiers = (*identifiers, stop_revision)
    if (
        any(type(value) is not int or value <= 0 for value in identifiers)
        or type(limit) is not int
        or not 1 <= limit <= MAX_REVISIONS
    ):
        message = "Assessment history requires exact IDs and bounded reads."
        raise ValueError(message)
    admission = budget or HistoryBudget()
    if not admission.admit():
        return ()
    page = _selected_page(site, page_id, title, selected_revision)
    identifier = start_revision or selected_revision
    if stop_revision is not None and identifier <= stop_revision:
        return ()
    if not admission.admit():
        return ()
    options = {"startid": identifier, "total": limit}
    if stop_revision is not None:
        if identifier == stop_revision + 1:
            options = {"revids": [identifier]}
        else:
            options["endid"] = stop_revision + 1
    site.loadrevisions(page, content=True, **options)
    # The supported ID-bounded loader has no public batch iterator.
    # Read its SDK result cache without another API call.
    revisions = sorted(
        (
            revision
            for revision in page._revisions.values()  # ruff: ignore[private-member-access] - SDK result cache after its supported batch loader.
            if revision.revid <= identifier
            and (stop_revision is None or revision.revid > stop_revision)
        ),
        key=lambda revision: revision.revid,
        reverse=True,
    )[:limit]
    result = []
    for revision in revisions:
        if (
            revision.revid != identifier
            or type(revision.parentid) is not int
            or revision.parentid < 0
        ):
            message = "Assessment history returned inconsistent parent IDs."
            raise ValueError(message)
        text = _revision_text(revision)
        if text is not None and (
            not isinstance(text, str) or len(text.encode()) > _MAX_TEXT_BYTES
        ):
            text = None
        result.append(
            HistoricalRevision(
                revision.revid,
                revision.parentid,
                revision.timestamp.replace(tzinfo=dt.UTC),
                text,
            ),
        )
        if text is None:
            break
        identifier = revision.parentid
    return tuple(result)
