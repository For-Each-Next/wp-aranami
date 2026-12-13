"""Inventory all dated featured and good homepage display sources.

The initial pass lists daily archives on Wiki Replicas and batch-loads
their content. Later passes append completed dates and check a rotating
slice for changed assignments and visibility. Canonical
subject IDs preserve the evidence through later article renames.
Historical featured introductions also use the former 特色条目 root,
verified at Wikipedia:典范条目/2013年8月20日 revision 52642498
on 9 November 2026. Directly authored historical introductions have a
separate, verified lead-subject reader under ``zhwiki.legacy``.
"""

from __future__ import annotations

import datetime as dt
import re
from itertools import batched
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl

from data.articles import homepage_archive
from data.homepage_metadata import ArchiveProgress
from data.runtime.progress import progress_work, report_progress
from shared.sources.quarry.revisions import (
    current_title_revisions,
    dated_archive_revisions,
)
from shared.sources.revisions import read_revision_contents
from shared.sources.wiki import read_current_pages
from tasks.zhwiki.legacy.homepage_displays import display_subject

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import TypedDict

    from mwparserfromhell.wikicode import Wikicode
    from pywikibot.site import BaseSite

    from shared.sources.wiki import WikiReader

    class _Appearance(TypedDict):
        """Match the archived columns before redirect resolution."""

        title: str
        field: str
        date: dt.date | None
        source_title: str
        source_revision: int
        source_timestamp: dt.datetime
        observed_at: dt.datetime


_RECONCILE_DAYS = 64
_INTRODUCTIONS = {
    "Wikipedia:典范条目/": "fa",
    "Wikipedia:典範條目/": "fa",
    "Wikipedia:典範条目/": "fa",
    "Wikipedia:特色条目/": "fa",
    "Wikipedia:特色條目/": "fa",
    "Wikipedia:特色列表/": "fl",
    "Wikipedia:优良条目/": "ga",
    "Wikipedia:優良條目/": "ga",
    "Wikipedia:優良条目/": "ga",
}
_ROOTS = {
    "Wikipedia:典范条目/": "maindateFA",
    "Wikipedia:优良条目/": "maindateGA",
}


def _dated_title(title: str) -> dt.date | None:
    """Recognize full daily titles while excluding introduction pages.

    Returns:
        Exact display day, or none for another archive subpage.
    """
    match = re.fullmatch(r".+/(\d{4})年(\d{1,2})月(\d{1,2})日", title)
    if match is None:
        return None
    try:
        return dt.date(*(int(value) for value in match.groups()))
    except ValueError:
        return None


def _subject(
    code: Wikicode,
    kinds: dict[str, str],
    site: BaseSite,
    *,
    read_daily: Callable[[str], str] | None = None,
) -> str:
    """Select a verified transclusion or historical bold lead subject.

    Returns:
        The primary article title, before canonical redirect resolution.

    An unsupported source propagates the historical reader's ValueError.
    """
    return display_subject(code, kinds, site, read_daily=read_daily)


def _sources(
    site: BaseSite,
    through: dt.date,
    covered: dt.date | None,
) -> dict[str, dict]:
    """Select dated heads for initialization or a daily append.

    Returns:
        Completed display pages keyed by their exact source titles.
    """
    if covered is None:
        rows = dated_archive_revisions(site, _ROOTS)
    else:
        titles = [
            root + f"{day.year}年{day.month}月{day.day}日"
            for root in _ROOTS
            for offset in range((through - covered).days)
            for day in [covered + dt.timedelta(days=offset + 1)]
        ]
        rows = current_title_revisions(site, titles)
    return {
        title: row
        for title, row in rows.items()
        if (day := _dated_title(title)) is not None and day <= through
    }


def _check_deadline(read: WikiReader) -> None:
    """Leave complete coverage untouched when a pass must pause.

    Raises:
        TimeoutError: The writer has reached its acquisition deadline.
    """
    if read.should_yield():
        message = "Paused the dated homepage inventory at a batch boundary."
        raise TimeoutError(message)


def _load_texts(
    read: WikiReader,
    rows: tuple[dict, ...],
    texts: dict[str, str],
) -> None:
    """Load only missing bodies at exact selected revision IDs."""
    pending = {
        row["revision_id"]: row for row in rows if row["title"] not in texts
    }
    if not pending:
        return
    _check_deadline(read)
    contents = read_revision_contents(
        read.site, pending, metadata=pending, require_availability=True
    )
    for identifier, row in pending.items():
        revision = contents[identifier]
        if revision is not None:
            texts[row["title"]] = revision.text


def _assignment(
    site: BaseSite, row: dict, text: str, daily_text: Callable[[str], str]
) -> str:
    """Inspect the verified source and retain its exact provenance.

    Returns:
        A single subject or an empty string for an empty slot.

    Raises:
        ValueError: A daily source has no verified subject format.
    """
    if not text.strip():
        return ""
    try:
        return _subject(
            mwparserfromhell.parse(text),
            _INTRODUCTIONS,
            site,
            read_daily=daily_text,
        )
    except ValueError as error:
        message = (
            f"Unsupported homepage archive {row['title']} "
            f"at revision {row['revision_id']}: {error}"
        )
        raise ValueError(message) from error


def _parse_batch(
    read: WikiReader,
    batch: tuple[dict, ...],
    sources: dict[str, dict],
    texts: dict[str, str],
    progress: ArchiveProgress | None,
) -> dict[str, str]:
    """Read exact archive subjects and checkpoint direct displays.

    Returns:
        Non-hidden assignments including explicit empty sources.
    """
    referenced = False

    def daily_text(title: str) -> str:
        """Reuse another archive's dated source, preserving redirects.

        Returns:
            Exact wikitext from the selected head.

        Raises:
            ValueError: The explicitly referenced source is unreadable.
        """
        nonlocal referenced
        referenced = True
        if title not in texts:
            if title in sources:
                _load_texts(read, (sources[title],), texts)
            else:
                _check_deadline(read)
                revision = read_current_pages(read.site, [title])[0].revision
                if revision is not None:
                    texts[title] = revision.text
        if title not in texts:
            message = f"Homepage archive source is unavailable: {title}."
            raise ValueError(message)
        return texts[title]

    _load_texts(read, batch, texts)
    subjects = {}
    for row in batch:
        title = row["title"]
        if title not in texts:
            continue
        referenced = False
        subject = _assignment(read.site, row, texts[title], daily_text)
        subjects[title] = subject
        # A reused daily source has mutable external dependencies.
        if not referenced and progress is not None:
            progress.record(row, subject)
    return subjects


def _acquire(
    read: WikiReader,
    through: dt.date,
    covered: dt.date | None,
    now: dt.datetime,
    *,
    progress: ArchiveProgress | None = None,
) -> pl.DataFrame:
    """Resume a complete inventory or append only new completed days.

    Returns:
        Canonical appearances with exact source revision provenance.
    """
    _check_deadline(read)
    return _appearances(
        read, _sources(read.site, through, covered), now, progress
    )


def _appearances(
    read: WikiReader,
    sources: dict[str, dict],
    now: dt.datetime,
    progress: ArchiveProgress | None = None,
) -> pl.DataFrame:
    """Resolve the selected dated assignments.

    Returns:
        Public appearances with current article IDs and redirects.
    """
    subjects = {}
    if progress is not None:
        subjects = {
            title: known
            for title, row in sources.items()
            if (known := progress.lookup(row)) is not None
        }
        progress.commit()
    texts = {}
    observations: list[_Appearance] = []
    for root, field in _ROOTS.items():
        titles = [title for title in sources if title.startswith(root)]
        pending = [sources[title] for title in titles if title not in subjects]
        checked = len(titles) - len(pending)
        report_progress("preparing", current=checked, total=len(titles))
        for batch in batched(pending, 50, strict=False):
            subjects.update(
                _parse_batch(read, batch, sources, texts, progress)
            )
            if progress is not None:
                progress.commit()
            checked += len(batch)
            report_progress("preparing", current=checked, total=len(titles))
        observations.extend(
            {
                "title": subject,
                "field": field,
                "date": _dated_title(title),
                "source_title": title,
                "source_revision": sources[title]["revision_id"],
                "source_timestamp": sources[title]["timestamp"],
                "observed_at": now,
            }
            for title in titles
            if (subject := subjects.get(title))
        )
    report_progress("preparing")
    targets = dict.fromkeys(row["title"] for row in observations)
    for batch in batched(targets, 500, strict=False):
        _check_deadline(read)
        read.resolve_many(batch)
    return pl.DataFrame(
        [
            {
                **row,
                "page_id": read.resolve_page_id(row["title"]),
                "title": read.resolve(row["title"]),
            }
            for row in observations
        ],
        schema=homepage_archive.SCHEMA,
    )


def _reconcile(
    read: WikiReader,
    through: dt.date,
    now: dt.datetime,
    previous: pl.DataFrame,
    covered: dt.date,
) -> pl.DataFrame:
    """Recheck one rotating slice of dated titles per daily append.

    Returns:
        Complete prior coverage with changed assignments recomputed,
        suppressed sources removed, and restorations included.
    """
    _check_deadline(read)
    days = [
        dt.date.fromordinal(day)
        for day in range(
            through.toordinal() - _RECONCILE_DAYS,
            dt.date(2001, 1, 1).toordinal(),
            -_RECONCILE_DAYS,
        )
        if day <= covered.toordinal()
    ]
    selected = previous.filter(pl.col("date").is_in(days))
    prior = dict(selected.select("source_title", "source_revision").rows())
    titles = {
        root + f"{day.year}年{day.month}月{day.day}日"
        for root in _ROOTS
        for day in days
    }
    current = current_title_revisions(read.site, sorted(titles.union(prior)))
    unchanged = {
        title
        for title, row in current.items()
        if row["text_visible"] and row["revision_id"] == prior.get(title)
    }
    stale = list(prior.keys() - unchanged)
    pending = {
        title: row for title, row in current.items() if title not in unchanged
    }
    retained = previous.filter(~pl.col("source_title").is_in(stale))
    if not pending:
        return retained
    return pl.concat([
        retained,
        _appearances(read, pending, now),
    ])


def collect(
    read: WikiReader,
    path: Path,
    *,
    now: dt.datetime,
) -> pl.DataFrame:
    """Initialize or extend the durable wiki-wide FA/GA inventory.

    Args:
        read: Existing authenticated, read-only wiki source cycle.
        path: Durable archive destination, isolated for previews.
        now: Actual aware UTC collection time.

    Returns:
        Every retained completed-day appearance. Future schedules are
        acquired separately and never written into this inventory.
    """
    through = now.date() - dt.timedelta(days=1)
    checkpoint = None

    def acquire(covered: dt.date | None) -> pl.DataFrame:
        """Acquire a locked pass and resume unfinished initialization.

        Returns:
            Complete evidence ready for validation and publication.
        """
        nonlocal checkpoint
        if covered is None:
            checkpoint = ArchiveProgress(path)
        return _acquire(read, through, covered, now, progress=checkpoint)

    with progress_work("homepage-archives"):
        result = homepage_archive.refresh(
            path,
            through,
            acquire,
            reconcile=lambda rows, covered: _reconcile(
                read, through, now, rows, covered
            ),
        )
        if checkpoint is not None:
            checkpoint.finish()
        return result
