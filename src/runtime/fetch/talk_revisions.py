"""Reconcile WikiProject revision IDs and archive their exact text."""

from __future__ import annotations

import datetime as dt
import logging
from bisect import bisect_left
from dataclasses import asdict, dataclass
from functools import partial
from itertools import batched
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
lazy import pywikibot

from data.collection_leases import collection_lease
from data.revisions import TALK_INVENTORY_SCHEMA, RevisionStore
from runtime.observability.collection_status import collection_run
from shared.config import (
    ARTICLE_REFRESH_MINUTES,
    PROJECT_DATA_SCOPES,
    PROJECT_TALK_PAGES,
)
from shared.identity import configure_pywikibot
from shared.project_base import select_members
from shared.review_sources import source_titles
from shared.sources.cycle import selected_base
from shared.sources.quarry.revisions import (
    TALK_REVISION_BATCH_SIZE,
    latest_talk_revision_ids,
    page_info,
    revision_metadata,
    talk_revision_ids,
    talk_revision_inventory,
)
from shared.sources.revisions import (
    read_revision_contents,
    revision_text_cache,
)
from shared.support.cache import ParquetCache
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.jobs import ARTICLE_HISTORY, TALK_REVISIONS, job_name
from shared.toolforge.state import STATE_DIRECTORY
lazy from data import project_base, revision_invalidations
lazy from data.project_data import read_snapshot

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot.site import BaseSite


_LOGGER = logging.getLogger(__name__)
_PAGE_BATCH = 256
_LATEST_PAGE_BATCH = 2048
_MAX_BATCHES = 32
_WIKI_SECONDS = 45
_BACKFILL_SECONDS = 900
_CURSOR_BYTES = 512
_TEXT_BATCH = 50
_TEXT_BATCHES = 32
_INPUT_SLICE_SECONDS = 20
_INPUT_PASS_SECONDS = 150
_PENDING_INVENTORY = ParquetCache(
    schema=TALK_INVENTORY_SCHEMA,
    contract="pending-talk-revision-scan:1",
    max_rows=1_000_000,
    max_bytes=32 * 1024 * 1024,
    observe=False,
)


@dataclass(frozen=True, slots=True)
class ScanProgress:
    """Identify the next replica batch and the scan coverage."""

    page_id: int = 0
    after: int = 0
    pages: int = 0
    revisions: int = 0
    complete: bool = False


class InventoryChangedError(ValueError):
    """Indicate disagreement between a talk scan and an exact lookup."""


def _cursor(path: Path) -> ScanProgress:
    """Resume at the saved page and last committed revision.

    Returns:
        A validated file cursor or the initial scan position.
    """
    try:
        value = read_json_object(path, _CURSOR_BYTES)
    except OSError, ValueError, RecursionError:
        return ScanProgress()
    integers: list[int] = []
    for key in ("page_id", "after", "pages", "revisions"):
        number = value.get(key, 0)
        if type(number) is not int or number < 0:
            return ScanProgress()
        integers.append(number)
    complete = value.get("complete", False)
    if type(complete) is not bool:
        return ScanProgress()
    return ScanProgress(*integers, complete=complete)


def archive(
    site: BaseSite,
    page_ids: list[int],
    store: RevisionStore,
    cursor: Path,
    *,
    backfill_deadline: float | None = None,
) -> ScanProgress:
    """Commit a slice of revision IDs before advancing its cursor.

    Args:
        site: Wiki owning these revision identifiers.
        page_ids: Sorted unique current talk page IDs in this project.
        store: Local index for the wiki's talk revisions.
        cursor: State file for the current position in this wiki's scan.
        backfill_deadline: End of the full recovery run, if active.

    Returns:
        The committed checkpoint for this slice. English scans record
        one current revision per page. Completed backfills are reused.
    """
    previous = _cursor(cursor)
    if previous.complete:
        return previous
    position = bisect_left(page_ids, previous.page_id)
    after = (
        previous.after
        if position < len(page_ids) and page_ids[position] == previous.page_id
        else 0
    )
    observed: list[tuple[int, int]] = []
    deadline = monotonic() + _WIKI_SECONDS
    if backfill_deadline is not None:
        deadline = min(deadline, backfill_deadline)
    latest_only = site.code == "en"
    page_batch = _LATEST_PAGE_BATCH if latest_only else _PAGE_BATCH
    for _ in range(_MAX_BATCHES):
        if position == len(page_ids) or monotonic() >= deadline:
            break
        pages = page_ids[position : position + page_batch]
        if latest_only:
            observed.extend(latest_talk_revision_ids(site, pages))
            position += len(pages)
            continue
        revisions = talk_revision_ids(
            site,
            pages,
            after=after,
            limit=TALK_REVISION_BATCH_SIZE,
        )
        observed.extend(revisions)
        if len(revisions) == TALK_REVISION_BATCH_SIZE:
            selected, after = revisions[-1]
            position = bisect_left(page_ids, selected, lo=position)
        else:
            position += len(pages)
            after = 0
    store.record_talk_revisions(observed)
    complete = position == len(page_ids)
    progress = ScanProgress(
        page_id=0 if complete else page_ids[position],
        after=0 if complete else after,
        pages=position,
        revisions=previous.revisions + len(observed),
        complete=complete,
    )
    atomic_json(cursor, asdict(progress), max_bytes=_CURSOR_BYTES)
    return progress


def _archive_project(
    runtime: Path,
    language: str,
    project: str,
    boundary: dt.date,
    *,
    backfill_deadline: float,
) -> ScanProgress:
    """Scan the project's member talks and central talk page.

    Returns:
        The last verified checkpoint committed for this project.

    Raises:
        RuntimeError: The required committed snapshot is unavailable.
        TimeoutError: A full scan needs another invocation to finish.
    """
    wiki = f"{language}wiki"
    snapshot = read_snapshot(wiki, project, boundary, runtime=runtime)
    if snapshot is None:
        message = f"The {wiki} project snapshot for {boundary} is unavailable."
        raise RuntimeError(message)
    site = pywikibot.Site(language, "wikipedia")
    talks = set(
        snapshot.tables["members"]["talk_page_id"].drop_nulls().to_list(),
    )
    (central,) = page_info(site, [PROJECT_TALK_PAGES[wiki]])
    if central.get("pageid"):
        talks.add(central["pageid"])
    pages = sorted(talks)
    store = RevisionStore.for_wiki(runtime, wiki)
    mode = "-latest" if language == "en" else ""
    suffix = f"-backfill-{boundary}"
    cursor = (
        runtime
        / STATE_DIRECTORY
        / f"{TALK_REVISIONS}-{wiki}{mode}{suffix}.json"
    )
    while True:
        progress = archive(
            site,
            pages,
            store,
            cursor,
            backfill_deadline=backfill_deadline,
        )
        _LOGGER.info(
            "%s talk revision inventory scanned %s/%s pages and %s revisions.",
            wiki,
            progress.pages,
            len(pages),
            progress.revisions,
        )
        if progress.complete:
            return progress
        if monotonic() >= backfill_deadline:
            message = f"The {wiki} talk revision backfill needs another run."
            raise TimeoutError(message)


def run(backfill: dt.date) -> None:
    """Rebuild talk indexes from a specific completed UTC boundary.

    Raises:
        ExceptionGroup: A configured wiki could not finish its work.
    """
    runtime = Path.cwd()
    deadline = monotonic() + _BACKFILL_SECONDS
    configure_pywikibot()
    failures = []
    with collection_run(TALK_REVISIONS, trigger="manual"):
        for language, project in PROJECT_DATA_SCOPES:
            try:
                _archive_project(
                    runtime,
                    language,
                    project,
                    backfill,
                    backfill_deadline=deadline,
                )
            except Exception as error:
                _LOGGER.exception(
                    "Talk revision inventory failed for %s.",
                    project,
                )
                failures.append(error)
        if failures:
            message = "Some talk revision inventories did not finish."
            raise ExceptionGroup(message, failures)


def _retire_hidden(store: RevisionStore, identifiers: pl.Series) -> set[int]:
    """Clear restricted text and allow later public restoration.

    Returns:
        Newly applied restrictions, including first observations.
    """
    cache = store.article_cache
    changed = set()
    unique = identifiers.unique().to_list()
    known = store.metadata_many(unique)
    for identifier in unique:
        archive = known.get(identifier, {})
        present = cache is not None and cache.metadata(identifier) is not None
        if archive.get("status") != "unavailable" or present:
            changed.add(identifier)
            store.unavailable(identifier, queue=False)
    return changed


def _invalidate_talks(store: RevisionStore, changed: pl.DataFrame) -> None:
    """Retire exact dependent observations before exposing new heads."""
    if store.runtime is None or changed.is_empty():
        return
    # A hidden revision transferred between owners can invalidate both.
    for rowset in (
        changed.unique("revision_id", keep="first"),
        changed.filter(pl.col("revision_id").is_duplicated()).unique(
            "revision_id", keep="last"
        ),
    ):
        if not rowset.is_empty():
            revision_invalidations.invalidate_talks(
                store.runtime,
                store.wiki,
                dict(rowset.select("revision_id", "page_id").iter_rows()),
            )


def _confirm_absence(
    site: BaseSite,
    store: RevisionStore,
    missing: pl.DataFrame,
) -> None:
    """Verify removals once, preserving bodies transferred by merges.

    Raises:
        InventoryChangedError: A revision still has its prior owner.
    """
    if missing.is_empty():
        return
    owners = dict(missing.select("revision_id", "page_id").iter_rows())
    exact = revision_metadata(site, owners)
    if any(
        row["page_id"] == owners[revision] for revision, row in exact.items()
    ):
        message = "The exact replica lookup disagrees with the talk scan."
        raise InventoryChangedError(message)
    for identifier, row in exact.items():
        if not row["text_visible"]:
            store.unavailable(identifier)
    candidates = owners.keys() - exact.keys()
    known = store.metadata_many(candidates)
    cache = store.article_cache
    pending = [
        identifier
        for identifier in candidates
        if known.get(identifier, {}).get("status") == "available"
        or (cache is not None and cache.metadata(identifier) is not None)
    ]
    if pending:
        checked = read_revision_contents(
            site,
            pending,
            require_availability=True,
            use_cache=False,
        )
        for identifier, content in checked.items():
            if content is None:
                store.unavailable(identifier)
            elif content.page_id == owners[identifier]:
                message = (
                    "The exact revision lookup disagrees with the talk scan."
                )
                raise InventoryChangedError(message)


def _reconcile_inventory(
    site: BaseSite,
    store: RevisionStore,
    pages: list[int],
    observed: pl.DataFrame,
) -> None:
    """Apply visibility changes for fully scanned talks."""
    _retire_hidden(
        store,
        observed.filter(~pl.col("text_visible"))["revision_id"],
    )
    _confirm_absence(
        site, store, store.missing_talk_revisions(pages, observed)
    )
    store.record_talk_revisions(
        observed.select("page_id", "revision_id").rows(),
    )
    store.record_talk_inventory(
        pages,
        observed,
        invalidate=partial(_invalidate_talks, store),
    )


def _scan_marker(page_id: int) -> pl.DataFrame:
    """Encode a fresh page boundary without a partially read history.

    Returns:
        The exact page cursor with no positive revision rows.
    """
    return pl.DataFrame(
        [(page_id, 0, False, 0, 0)],
        schema=TALK_INVENTORY_SCHEMA,
        orient="row",
    )


def _matching_pages(
    completed: list[int],
    rows: pl.DataFrame,
    heads: pl.DataFrame,
    store: RevisionStore,
) -> list[int]:
    """Reject changed heads while retiring newly restricted evidence.

    Returns:
        Completed histories agreeing with their pinned source cycle,
        plus historical talks that left the current project.
    """
    expected = heads.filter(pl.col("page_id").is_in(completed))
    current = rows.filter(pl.col("revision_id") == pl.col("talk_head"))
    drift = expected.join(
        current,
        on=["page_id", "revision_id", "text_visible", "parent_id"],
        how="anti",
    )
    mixed = (
        rows
        .group_by("page_id")
        .agg(pl.col("talk_head").n_unique())
        .filter(
            pl.col("talk_head") != 1,
        )
    )
    changed = set(drift["page_id"]) | set(mixed["page_id"])
    if changed:
        hidden = rows.filter(
            pl.col("page_id").is_in(changed), ~pl.col("text_visible")
        )
        _retire_hidden(store, hidden["revision_id"])
        _invalidate_talks(store, hidden)
        _LOGGER.info(
            "%s deferred %s talks with changed heads.",
            store.wiki,
            len(changed),
        )
    return [page for page in completed if page not in changed]


def _scan_inventory(  # ruff: ignore[too-many-arguments] - Explicit scope and cursor.
    site: BaseSite,
    pages: list[int],
    store: RevisionStore,
    path: Path,
    should_yield: Callable[[], bool] | None = None,
    *,
    heads: pl.DataFrame | None = None,
) -> bool:
    """Commit complete page ranges and save a trailing unfinished talk.

    Returns:
        Whether the selected sweep completed within this slice.

    Raises:
        InventoryChangedError: The exact lookup conflicts with the scan.
    """
    pending = _PENDING_INVENTORY.read(path)
    if not pages and pending.is_empty():
        return True
    resume = pending["page_id"].first() or 0
    position = bisect_left(pages, resume)
    start = position
    pending = pending.filter(
        pl.col("page_id") == (pages[start] if start < len(pages) else 0),
        pl.col("revision_id") > 0,
    )
    last = pending["revision_id"].max()
    after = last if isinstance(last, int) else 0
    observed = [pending]
    deadline = monotonic() + _INPUT_SLICE_SECONDS
    for _ in range(_MAX_BATCHES):
        if position == len(pages) or _slice_finished(deadline, should_yield):
            break
        selected = pages[position : position + _PAGE_BATCH]
        chunk = talk_revision_inventory(
            site,
            selected,
            after=after,
            limit=TALK_REVISION_BATCH_SIZE,
        )
        observed.append(chunk)
        if chunk.height == TALK_REVISION_BATCH_SIZE:
            page, after = chunk.select("page_id", "revision_id").row(-1)
            position = bisect_left(pages, page, lo=position)
        else:
            position += len(selected)
            after = 0
    accumulated = pl.concat(observed)
    completed = pages[start:position]
    if completed and heads is not None:
        completed = _matching_pages(completed, accumulated, heads, store)
    if completed:
        try:
            _reconcile_inventory(
                site,
                store,
                completed,
                accumulated.filter(pl.col("page_id").is_in(completed)),
            )
        except InventoryChangedError:
            # Even with the same head, the old partial scan can differ.
            # Restart from the page boundary.
            _PENDING_INVENTORY.write(path, _scan_marker(pages[start]))
            raise
    next_page = pages[position] if position < len(pages) else 0
    remainder = accumulated.filter(pl.col("page_id") == next_page)
    if next_page and remainder.is_empty():
        remainder = _scan_marker(next_page)
    _PENDING_INVENTORY.write(path, remainder)
    _LOGGER.info(
        "%s completed talk inventories for %s/%s pages in this sweep.",
        store.wiki,
        position,
        len(pages),
    )
    return next_page == 0 and len(completed) == position - start


def _talk_heads(
    members: pl.DataFrame,
    pages: pl.DataFrame,
    wiki: str,
) -> pl.DataFrame:
    """Select member and central talks from one Replica observation.

    Returns:
        One row per existing talk with its parent and text visibility.
        Missing revision metadata cannot authorize local text reuse.
    """
    namespace, title = source_titles(wiki)[0]
    central = pages.filter(
        pl.col("page_namespace") == namespace,
        pl.col("page_title") == title,
    ).select(
        "page_id",
        pl.col("page_latest").alias("revision_id"),
        ((pl.col("deleted") & 1) == 0).alias("text_visible"),
        pl.col("page_parent_id").alias("parent_id"),
    )
    heads = members.select(
        pl.col("talk_page_id").alias("page_id"),
        pl.col("talk_revision").alias("revision_id"),
        ((pl.col("talk_deleted") & 1) == 0).alias("text_visible"),
        pl.col("talk_parent_id").alias("parent_id"),
    )
    return (
        pl
        .concat([heads, central])
        .filter(pl.col("page_id") > 0, pl.col("revision_id") > 0)
        .unique("page_id", keep="last")
    )


def _apply_heads(
    site: BaseSite,
    store: RevisionStore,
    changed: pl.DataFrame,
) -> list[int]:
    """Extend confirmed histories from the newly observed parent link.

    Returns:
        Talks requiring a bounded history scan because they contain
        gaps or a non-linear history.
    """
    direct = changed.filter(
        pl.col("text_visible").is_not_null(),
        pl.col("parent_id").is_not_null(),
        (pl.col("parent_id") == pl.col("revision_id_prior").fill_null(0))
        | (pl.col("revision_id") == pl.col("revision_id_prior")),
    )
    if not direct.is_empty():
        pages = direct["page_id"].to_list()
        previous = (
            store
            .talk_inventory()
            .filter(pl.col("page_id").is_in(pages))
            .join(direct, on=["page_id", "revision_id"], how="anti")
            .join(
                direct.select("page_id", pl.col("revision_id").alias("head")),
                on="page_id",
            )
            .with_columns(pl.col("head").alias("talk_head"))
            .select(list(TALK_INVENTORY_SCHEMA))
        )
        additions = direct.select(
            "page_id",
            "revision_id",
            "text_visible",
            "parent_id",
            pl.col("revision_id").alias("talk_head"),
        )
        _reconcile_inventory(
            site, store, pages, pl.concat([previous, additions])
        )
    return (
        changed
        .join(direct, on="page_id", how="anti")["page_id"]
        .sort()
        .to_list()
    )


def _refresh_current_talks(
    site: BaseSite,
    heads: pl.DataFrame,
    store: RevisionStore,
    should_yield: Callable[[], bool] | None,
) -> bool:
    """Reconcile unseen, changed or newly restricted current talk heads.

    Returns:
        Whether the selected changed talk pages are fully reconciled.
    """
    prior = store.observed_talk_heads().join(
        store.talk_inventory().select("page_id", "revision_id", "parent_id"),
        on=["page_id", "revision_id"],
    )
    changed = heads.join(
        prior,
        on="page_id",
        how="left",
        suffix="_prior",
    ).filter(
        pl.col("revision_id").ne_missing(pl.col("revision_id_prior"))
        | pl.col("text_visible").ne_missing(pl.col("text_visible_prior"))
        | pl.col("parent_id").ne_missing(pl.col("parent_id_prior")),
    )
    if changed.is_empty():
        return True
    pages = _apply_heads(site, store, changed)
    if not pages:
        return True
    hidden = changed.filter(
        pl.col("page_id").is_in(pages),
        ~pl.col("text_visible"),
    )
    _retire_hidden(store, hidden["revision_id"])
    _invalidate_talks(store, hidden)
    return _scan_inventory(
        site,
        pages,
        store,
        store.root / "pending-talk-revision-scan.parquet",
        should_yield,
        heads=heads,
    )


def _refresh_historical_talks(
    site: BaseSite,
    heads: pl.DataFrame,
    store: RevisionStore,
    window: str,
    should_yield: Callable[[], bool] | None,
) -> bool:
    """Resume the sweep and checkpoint its completed UTC window.

    Returns:
        Whether this wiki's history scan has finished for the window.
    """
    receipt = store.root / "historical-talk-inventory.json"
    try:
        if read_json_object(receipt, _CURSOR_BYTES).get("window") == window:
            return True
    except FileNotFoundError, ValueError, RecursionError:
        pass
    pages = (
        pl
        .concat([
            heads["page_id"],
            store.observed_talk_heads()["page_id"],
            store.talk_revisions()["page_id"].unique(),
        ])
        .unique()
        .sort()
        .to_list()
    )
    complete = _scan_inventory(
        site,
        pages,
        store,
        store.root / "pending-historical-talk-scan.parquet",
        should_yield,
        heads=heads,
    )
    if complete:
        atomic_json(receipt, {"window": window}, max_bytes=_CURSOR_BYTES)
    return complete


def _text_batches(
    pending: pl.DataFrame,
    path: Path,
) -> list[tuple[list[int], bool]]:
    """Make room for recent edits while steadily advancing the backlog.

    Returns:
        Exact IDs and whether they advance the backlog cursor.
    """
    previous = _cursor(path).after
    identifiers = pending["revision_id"].unique().sort()
    recent = identifiers.tail(_TEXT_BATCH)
    backlog = identifiers.head(max(0, len(identifiers) - _TEXT_BATCH))
    following = backlog.filter(backlog > previous)
    if following.is_empty():
        following = backlog
    if recent.is_empty():
        return []
    return [
        (recent.to_list(), False),
        *(
            (list(batch), True)
            for batch in batched(
                following.head((_TEXT_BATCHES - 1) * _TEXT_BATCH),
                _TEXT_BATCH,
                strict=False,
            )
        ),
    ]


def _checkpoint_text(path: Path, identifier: int) -> None:
    """Move past one committed batch without closing unresolved IDs."""
    atomic_json(path, {"after": identifier}, max_bytes=_CURSOR_BYTES)


def _slice_finished(
    deadline: float,
    should_yield: Callable[[], bool] | None,
) -> bool:
    """Check the local request budget and the caller's idle window.

    Returns:
        Whether the next source request should wait for another slice.
    """
    return monotonic() >= deadline or (
        should_yield is not None and should_yield()
    )


def _body_batch(
    site: BaseSite,
    store: RevisionStore,
    rows: pl.DataFrame,
) -> list[int]:
    """Reuse validated bodies and request only exact unretained IDs.

    Returns:
        The revision IDs with confirmed and retained public text.
    """
    owners = dict(rows.select("revision_id", "page_id").iter_rows())
    packed = store.mirrored_texts(owners, durable=True)
    verified = []
    missing = {}
    for row in rows.iter_rows(named=True):
        identifier = row["revision_id"]
        if packed[identifier] is not None:
            verified.append(identifier)
        else:
            if row.get("timestamp") is None:
                row.pop("timestamp", None)
            missing[identifier] = row
    if missing:
        with revision_text_cache(None, factory=lambda _wiki: store):
            fetched = read_revision_contents(
                site,
                list(missing),
                require_availability=True,
                metadata=missing,
                defer_unverified=True,
            )
        if deferred := missing.keys() - fetched.keys():
            _LOGGER.warning(
                "%s deferred unverified revision bodies for retry: %s.",
                store.wiki,
                sorted(deferred),
            )
        verified.extend(
            revision for revision, body in fetched.items() if body is not None
        )
    return verified


def _audit_loose_bodies(
    site: BaseSite,
    store: RevisionStore,
    rows: pl.DataFrame,
    should_yield: Callable[[], bool] | None,
    *,
    talk: bool,
) -> None:
    """Repair one bounded sample of loose files after primary work."""
    if store.project_archive is not None or (
        should_yield is not None and should_yield()
    ):
        return
    kind = "talk" if talk else "article"
    path = store.root / f"{kind}-body-audit.json"
    try:
        cursor = read_json_object(path, _CURSOR_BYTES)
    except FileNotFoundError, ValueError, RecursionError:
        cursor = {}
    today = dt.datetime.now(dt.UTC).date().isoformat()
    if cursor.get("finished_on") == today:
        return
    after = cursor.get("after", 0)
    if type(after) is not int or not 0 <= after < (1 << 63):
        after = 0
    candidates = rows.filter(
        pl.col("revision_id") > after,
        pl.col("text_visible"),
        pl.col("body_retained"),
    )
    sample = candidates.bottom_k(_TEXT_BATCH, by="revision_id")
    if not sample.is_empty():
        _body_batch(site, store, sample)
    progress = (
        {"after": sample["revision_id"].max()}
        if candidates.height > _TEXT_BATCH
        else {"finished_on": today}
    )
    atomic_json(path, progress, max_bytes=_CURSOR_BYTES)


def _fill_bodies(
    site: BaseSite,
    store: RevisionStore,
    articles: pl.DataFrame,
    talks: pl.DataFrame,
    should_yield: Callable[[], bool] | None,
) -> None:
    """Collect subjects and talks in one bounded exact-ID queue.

    Raises:
        InventoryChangedError: Selected IDs span conflicting owners.
    """
    pending = pl.concat([
        rows.filter(
            pl.col("text_visible"),
            ~pl.col("body_retained"),
        ).select("revision_id")
        for rows in (articles, talks)
    ])
    if pending.is_empty():
        return
    path = store.root / "revision-text-progress.json"
    deadline = monotonic() + _INPUT_SLICE_SECONDS * 2
    batches = _text_batches(pending, path)
    selected = pl.col("revision_id").is_in([
        key for batch, _ in batches for key in batch
    ])
    subjects = articles.filter(selected)
    discussion = talks.filter(selected)
    rows = pl.concat([subjects, discussion], how="diagonal")
    if rows["revision_id"].is_duplicated().any():
        message = "Revision inventory contains conflicting owners."
        raise InventoryChangedError(message)
    done = []
    try:
        for identifiers, advance in batches:
            if _slice_finished(deadline, should_yield):
                break
            done.extend(
                _body_batch(
                    site,
                    store,
                    rows.filter(pl.col("revision_id").is_in(identifiers)),
                ),
            )
            if advance:
                _checkpoint_text(path, identifiers[-1])
    finally:
        if done:
            store.record_article_bodies(
                subjects.filter(pl.col("revision_id").is_in(done))[
                    "revision_id"
                ].to_list()
            )
            store.record_talk_bodies(
                discussion.filter(pl.col("revision_id").is_in(done))[
                    "revision_id"
                ].to_list()
            )
    _LOGGER.info(
        "%s retained %s revision bodies from %s pending.",
        store.wiki,
        len(done),
        pending.height,
    )


def _article_heads(
    members: pl.DataFrame,
    store: RevisionStore,
) -> pl.DataFrame:
    """Select subject visibility and ancestry from the shared base.

    Returns:
        Confirmed public subjects with their body coverage.
    """
    articles = (
        members
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
            pl.col("page_id") > 0,
            pl.col("page_revision") > 0,
        )
        .select(
            "page_id",
            pl.col("page_revision").alias("revision_id"),
            ((pl.col("page_deleted") & 1) == 0).alias("text_visible"),
            pl.col("page_parent_id").alias("parent_id"),
            pl.col("page_rev_timestamp").alias("timestamp"),
        )
        .sort("revision_id")
    )
    restricted = articles.filter(~pl.col("text_visible"))
    changed = _retire_hidden(store, restricted["revision_id"])
    if changed and store.runtime is not None:
        affected = dict(
            restricted
            .filter(pl.col("revision_id").is_in(changed))
            .select("revision_id", "page_id")
            .iter_rows()
        )
        revision_invalidations.invalidate(
            store.runtime,
            store.wiki,
            set(affected.values()),
            restricted=affected,
        )
    keys = ["page_id", "revision_id"]
    public = articles.filter(pl.col("text_visible"))
    selected = store.select_article_revisions(
        articles.select(keys), public["revision_id"]
    )
    return public.join(selected, on=keys)


def _fill_revision_bodies(
    site: BaseSite,
    members: pl.DataFrame,
    store: RevisionStore,
    should_yield: Callable[[], bool] | None,
) -> None:
    """Advance missing bodies before rotating through durable files."""
    articles = _article_heads(members, store)
    talks = store.talk_inventory().select(
        "page_id",
        "revision_id",
        "parent_id",
        "text_visible",
        "body_retained",
    )
    _fill_bodies(site, store, articles, talks, should_yield)
    _audit_loose_bodies(site, store, articles, should_yield, talk=False)
    _audit_loose_bodies(site, store, talks, should_yield, talk=True)


def refresh_inputs(
    now: dt.datetime,
    *,
    membership_reader: Callable[[BaseSite, str], pl.DataFrame] | None = None,
    historical: bool = False,
    should_yield: Callable[[], bool] | None = None,
) -> bool:
    """Commit a resumable slice of wiki revision inventory and text.

    Args:
        now: UTC cycle used to select the shared project observations.
        membership_reader: Reader pinned to the current project base.
        historical: Reconcile all talk history for this UTC window.
        should_yield: Optional caller signal to stop at the next batch.

    Returns:
        Whether both selected inventory sweeps completed. An incomplete
        or already-owned slice can resume safely on the next invocation.

    Raises:
        ExceptionGroup: Some source or storage attempts failed. Other
            scopes and independently committed work remain available.
    """  # ruff: ignore[docstring-extraneous-exception] - Stage errors propagate.
    runtime = Path.cwd()
    with collection_lease(runtime, job_name(TALK_REVISIONS)) as acquired:
        if not acquired:
            return False
        return _refresh_inputs(
            runtime,
            now,
            membership_reader,
            historical=historical,
            should_yield=should_yield,
        )


def _revision_members(
    site: BaseSite,
    project: str,
    now: dt.datetime | None,
    reader: Callable[[BaseSite, str], pl.DataFrame] | None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Validate a published observation before changing coverage.

    Returns:
        Complete membership and talk heads from the same capture.

    Raises:
        ValueError: The selected project has no usable capture.
    """
    wiki = site.dbName()
    base = selected_base(wiki) or project_base.read(wiki, cycle=now)
    if base is None:
        message = f"Revision collection requires a published {wiki} base."
        raise ValueError(message)
    members = (
        reader(site, project)
        if reader is not None
        else select_members(base.members, wiki, project)
    )
    if members.is_empty():
        message = "Revision collection requires complete membership."
        raise ValueError(message)
    return members, _talk_heads(members, base.pages, wiki)


def _refresh_inputs(
    runtime: Path,
    now: dt.datetime,
    membership_reader: Callable[[BaseSite, str], pl.DataFrame] | None,
    *,
    historical: bool,
    should_yield: Callable[[], bool] | None,
) -> bool:
    """Advance the requested mode under the shared writer lease.

    Returns:
        The combined completion of both configured wiki scopes.

    Raises:
        ExceptionGroup: Some independent attempts failed.
    """
    configure_pywikibot()
    failures: list[Exception] = []
    complete = True
    window = now.astimezone(dt.UTC).strftime("%Y%m%dT%H")
    deadline = monotonic() + _INPUT_PASS_SECONDS
    job = ARTICLE_HISTORY if historical else TALK_REVISIONS
    # Alternate first admission when the backlog spans several slices.
    scopes = PROJECT_DATA_SCOPES
    if (now.minute // ARTICLE_REFRESH_MINUTES) % 2:
        scopes = tuple(reversed(scopes))
    with collection_run(job, trigger="scheduled") as execution:
        for language, project in scopes:
            if _slice_finished(deadline, should_yield):
                complete = False
                break
            try:
                site = pywikibot.Site(language, "wikipedia")
                members, heads = _revision_members(
                    site,
                    project,
                    None if historical else now,
                    membership_reader,
                )
                store = RevisionStore.for_wiki(runtime, site.dbName())
            except Exception as error:
                _LOGGER.exception(
                    "Could not load revision scope for %s.",
                    project,
                )
                execution.fail(error)
                failures.append(error)
                continue
            if historical:
                stages = (
                    partial(
                        _refresh_historical_talks,
                        site,
                        heads,
                        store,
                        window,
                        should_yield,
                    ),
                )
            else:
                stages = (
                    partial(
                        _refresh_current_talks,
                        site,
                        heads,
                        store,
                        should_yield,
                    ),
                    partial(
                        _fill_revision_bodies,
                        site,
                        members,
                        store,
                        should_yield,
                    ),
                )
            for stage in stages:
                if _slice_finished(deadline, should_yield):
                    complete = False
                    break
                try:
                    complete = stage() is not False and complete
                except Exception as error:
                    _LOGGER.exception(
                        "Revision input collection failed for %s.",
                        project,
                    )
                    execution.fail(error)
                    failures.append(error)
        if failures:
            message = "Some revision input slices could not commit."
            raise ExceptionGroup(message, failures)
    return complete
