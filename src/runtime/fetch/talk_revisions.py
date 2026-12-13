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
from runtime.fetch.project_observations import collect_project_membership
from runtime.observability.collection_status import collection_run
from shared.config import PROJECT_DATA_SCOPES, PROJECT_TALK_PAGES
from shared.identity import configure_pywikibot
from shared.sources.quarry.revisions import (
    TALK_REVISION_BATCH_SIZE,
    latest_talk_revision_ids,
    page_info,
    revision_text_visibility,
    talk_revision_ids,
    talk_revision_inventory,
)
from shared.sources.revisions import (
    read_revision_contents,
    revision_text_cache,
)
from shared.sources.template_aliases import template_alias_cache
from shared.support.cache import ParquetCache
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.jobs import ARTICLE_HISTORY, TALK_REVISIONS, job_name
from shared.toolforge.state import STATE_DIRECTORY
lazy from data.caching import project_observations as hourly_cache
lazy from data.project_data import read_snapshot
lazy from tasks.articles import assessment_history, revision_timeline

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot.site import BaseSite

    from shared.sources.revisions import RevisionContent

_LOGGER = logging.getLogger(__name__)
_PAGE_BATCH = 256
_LATEST_PAGE_BATCH = 2048
_MAX_BATCHES = 32
_WIKI_SECONDS = 45
_BACKFILL_SECONDS = 900
_CURSOR_BYTES = 512
_TEXT_BATCH = 50
_TEXT_BATCHES = 16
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
        A checkpoint that accepts the earlier two-field cursor format.
    """
    try:
        value = read_json_object(path, _CURSOR_BYTES)
    except OSError, ValueError, RecursionError:
        return ScanProgress()
    integers = [
        value.get(key, 0) for key in ("page_id", "after", "pages", "revisions")
    ]
    complete = value.get("complete", False)
    if (
        all(type(number) is int and number >= 0 for number in integers)
        and type(complete) is bool
    ):
        return ScanProgress(*integers, complete=complete)
    return ScanProgress()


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
        one current revision per page. Backfills reuse a completed
        checkpoint and recurring scans start over.
    """
    previous = _cursor(cursor)
    if previous.complete:
        if backfill_deadline is not None:
            return previous
        previous = ScanProgress()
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


def _timeline_members(
    runtime: Path,
    cycle: dt.datetime,
    fallback: pl.DataFrame,
) -> pl.DataFrame:
    """Select the saved membership for one chart collection pass.

    Returns:
        Current-hour member heads or the committed daily fallback.
    """
    if cycle.hour == 0:
        return fallback
    cache, path = hourly_cache.cache("zhwiki", "电子游戏", cycle)
    members = cache.read(runtime / path)
    if members.is_empty():
        return fallback
    return members.rename({"page_rev_latest": "rev_id"})


def _archive_project(  # ruff: ignore[too-many-arguments] - Separate recurring and manual boundaries.
    runtime: Path,
    language: str,
    project: str,
    boundary: dt.date,
    *,
    backfill_deadline: float | None,
    cycle: dt.datetime | None,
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
    suffix = f"-backfill-{boundary}" if backfill_deadline is not None else ""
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
        if progress.complete or backfill_deadline is None:
            if cycle is not None and (language, project) == (
                "zh",
                "电子游戏",
            ):
                members = snapshot.tables["members"]
                try:
                    revision_timeline.refresh(
                        site,
                        _timeline_members(runtime, cycle, members),
                        runtime=runtime,
                    )
                finally:
                    with (
                        revision_text_cache(None, factory=lambda _wiki: store),
                        template_alias_cache(
                            runtime / "cache/template-aliases",
                        ),
                    ):
                        assessment_history.refresh(
                            site,
                            members,
                            runtime=runtime,
                            observed_at=dt.datetime.fromisoformat(
                                snapshot.manifest["finished_at"],
                            ),
                        )
            return progress
        if monotonic() >= backfill_deadline:
            message = f"The {wiki} talk revision backfill needs another run."
            raise TimeoutError(message)


def run(now: dt.datetime, *, backfill: dt.date | None = None) -> None:
    """Advance talk inventories and the saved project timeline inputs.

    Args:
        now: The current UTC cycle used by the recurring archive.
        backfill: Exact UTC snapshot boundary for a full recovery.

    Raises:
        ExceptionGroup: A configured wiki could not finish its work.
    """
    runtime = Path.cwd()
    boundary = backfill if backfill is not None else now.date()
    deadline = (
        monotonic() + _BACKFILL_SECONDS if backfill is not None else None
    )
    configure_pywikibot()
    failures = []
    with collection_run(
        TALK_REVISIONS,
        trigger="manual" if backfill is not None else "scheduled",
    ):
        for language, project in PROJECT_DATA_SCOPES:
            try:
                _archive_project(
                    runtime,
                    language,
                    project,
                    boundary,
                    backfill_deadline=deadline,
                    cycle=now if backfill is None else None,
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


def _retire_hidden(store: RevisionStore, identifiers: pl.Series) -> None:
    """Clear restricted text and allow later public restoration."""
    cache = store.article_cache
    for identifier in identifiers.unique():
        archive = store.metadata(identifier) or {}
        present = cache is not None and cache.metadata(identifier) is not None
        if archive.get("status") != "unavailable" or present:
            store.unavailable(identifier)


def _confirm_absence(
    site: BaseSite,
    store: RevisionStore,
    identifiers: pl.Series,
) -> dict[int, RevisionContent | None]:
    """Recheck missing IDs before clearing any managed bodies.

    Returns:
        Exact visibility and ownership for revisions with local bodies.
    """
    cache = store.article_cache
    known = [
        identifier
        for identifier in identifiers.unique()
        if (store.metadata(identifier) or {}).get("status") == "available"
        or (cache is not None and cache.metadata(identifier) is not None)
    ]
    if not known:
        return {}
    with revision_text_cache(None, factory=lambda _wiki: store):
        return read_revision_contents(site, known, require_availability=True)


def _reconcile_inventory(
    site: BaseSite,
    store: RevisionStore,
    pages: list[int],
    observed: pl.DataFrame,
) -> None:
    """Apply visibility changes for fully scanned talks.

    Raises:
        InventoryChangedError: A supposedly omitted ID is still present.
    """
    _retire_hidden(
        store,
        observed.filter(~pl.col("text_visible"))["revision_id"],
    )
    missing = store.missing_talk_revisions(pages, observed)
    # A history merge can move a revision. Check its live status before
    # treating absence from one page as a restriction on its body.
    exact = revision_text_visibility(site, missing["revision_id"])
    if not missing.join(
        exact,
        on=["page_id", "revision_id"],
        how="semi",
    ).is_empty():
        message = "The exact replica lookup disagrees with the talk scan."
        raise InventoryChangedError(message)
    checked = _confirm_absence(site, store, missing["revision_id"])
    if any(
        (content := checked.get(identifier)) is not None
        and content.page_id == page_id
        for page_id, identifier in missing.iter_rows()
    ):
        message = "The exact revision lookup disagrees with the talk scan."
        raise InventoryChangedError(message)
    store.record_talk_revisions(
        observed.select("page_id", "revision_id").rows(),
    )
    store.record_talk_inventory(pages, observed)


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


def _scan_inventory(
    site: BaseSite,
    pages: list[int],
    store: RevisionStore,
    path: Path,
    should_yield: Callable[[], bool] | None = None,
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
    after = pending["revision_id"].max() or 0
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
    return next_page == 0


def _talk_heads(
    site: BaseSite,
    members: pl.DataFrame,
    wiki: str,
) -> pl.DataFrame:
    """Collect exact member talk and central project talk heads.

    Returns:
        One positive replica head per existing talk page.
    """
    heads = members.select(
        pl.col("talk_page_id").alias("page_id"),
        pl.col("talk_revision").alias("revision_id"),
    ).drop_nulls()
    (central,) = page_info(site, [PROJECT_TALK_PAGES[wiki]])
    if central.get("pageid") and central.get("lastrevid"):
        heads = pl.concat([
            heads,
            pl.DataFrame(
                [(central["pageid"], central["lastrevid"])],
                schema=heads.schema,
                orient="row",
            ),
        ])
    return heads.unique("page_id", keep="last")


def _refresh_current_talks(
    site: BaseSite,
    members: pl.DataFrame,
    store: RevisionStore,
    should_yield: Callable[[], bool] | None,
) -> bool:
    """Reconcile unseen, changed or newly restricted current talk heads.

    Returns:
        Whether the selected changed talk pages are fully reconciled.
    """
    heads = _talk_heads(site, members, store.wiki)
    visibility = revision_text_visibility(site, heads["revision_id"])
    _retire_hidden(
        store,
        visibility.filter(~pl.col("text_visible"))["revision_id"],
    )
    current = heads.join(visibility, on=["page_id", "revision_id"], how="left")
    changed = current.join(
        store.observed_talk_heads(),
        on="page_id",
        how="left",
        suffix="_prior",
    ).filter(
        pl.col("revision_id").ne_missing(pl.col("revision_id_prior"))
        | pl.col("text_visible").ne_missing(pl.col("text_visible_prior")),
    )
    return _scan_inventory(
        site,
        changed["page_id"].sort().to_list(),
        store,
        store.root / "pending-talk-revision-scan.parquet",
        should_yield,
    )


def _refresh_historical_talks(
    site: BaseSite,
    members: pl.DataFrame,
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
            _talk_heads(site, members, store.wiki)["page_id"],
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


def _fill_talk_bodies(
    site: BaseSite,
    store: RevisionStore,
    should_yield: Callable[[], bool] | None,
) -> None:
    """Backfill readable bodies from the committed talk inventory."""
    pending = store.talk_inventory().filter(
        pl.col("text_visible") & ~pl.col("body_retained"),
    )
    path = store.root / "talk-text-progress.json"
    deadline = monotonic() + _INPUT_SLICE_SECONDS
    done: list[int] = []
    for identifiers, advance in _text_batches(pending, path):
        if _slice_finished(deadline, should_yield):
            break
        with revision_text_cache(None, factory=lambda _wiki: store):
            fetched = read_revision_contents(
                site,
                identifiers,
                require_availability=True,
            )
        done.extend(
            identifier
            for identifier, content in fetched.items()
            if content is not None
        )
        if advance:
            _checkpoint_text(path, identifiers[-1])
    store.record_talk_bodies(done)
    _LOGGER.info("%s retained %s talk revision bodies.", store.wiki, len(done))


def _article_batch(
    site: BaseSite,
    store: RevisionStore,
    rows: pl.DataFrame,
) -> list[int]:
    """Reuse SQL-validated text and fetch missing article heads.

    Returns:
        The exact article IDs with retained, verified text.
    """
    verified = []
    missing = {}
    for identifier, page, visible in rows.select(
        "revision_id",
        "page_id",
        "text_visible",
    ).iter_rows():
        if visible and store.reuse_article_body(identifier, page):
            verified.append(identifier)
        else:
            missing[identifier] = page
    if not missing:
        return verified
    fetched = read_revision_contents(
        site,
        missing,
        require_availability=True,
        use_cache=False,
    )
    for identifier, content in fetched.items():
        if content is None:
            store.unavailable(identifier)
        elif (content.page_id, content.revision_id) == (
            missing[identifier],
            identifier,
        ):
            store.put_content(content.store_fields())
            verified.append(identifier)
    return verified


def _fill_article_bodies(
    site: BaseSite,
    members: pl.DataFrame,
    store: RevisionStore,
    should_yield: Callable[[], bool] | None,
) -> None:
    """Verify article text availability and archive selected heads."""
    articles = (
        members
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
        )
        .select("page_id", pl.col("page_revision").alias("revision_id"))
        .filter((pl.col("page_id") > 0) & (pl.col("revision_id") > 0))
        .sort("revision_id")
    )
    prior = store.article_head_revisions()
    retired = prior.join(articles, on="revision_id", how="anti")
    visibility = revision_text_visibility(
        site,
        pl.concat([articles["revision_id"], retired["revision_id"]]),
    )
    _retire_hidden(
        store,
        visibility.filter(~pl.col("text_visible"))["revision_id"],
    )
    _confirm_absence(
        site,
        store,
        retired.join(visibility, on="revision_id", how="anti")["revision_id"],
    )
    public = articles.join(
        visibility.filter(pl.col("text_visible")),
        on=["page_id", "revision_id"],
        how="semi",
    )["revision_id"]
    selected = store.select_article_revisions(articles, public).join(
        visibility,
        on=["page_id", "revision_id"],
        how="left",
    )
    pending = selected.filter(
        pl.col("text_visible").is_null()
        | (pl.col("text_visible") & ~pl.col("body_retained")),
    )
    path = store.root / "article-text-progress.json"
    deadline = monotonic() + _INPUT_SLICE_SECONDS
    done: list[int] = []
    for identifiers, advance in _text_batches(pending, path):
        if _slice_finished(deadline, should_yield):
            break
        done.extend(
            _article_batch(
                site,
                store,
                pending.filter(pl.col("revision_id").is_in(identifiers)),
            ),
        )
        if advance:
            _checkpoint_text(path, identifiers[-1])
    store.record_article_bodies(done)
    _LOGGER.info(
        "%s retained %s current article bodies.",
        store.wiki,
        len(done),
    )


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
        membership_reader: Optional complete live membership reader for
            polling more frequently than the shared hourly observation.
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
    now: dt.datetime,
    reader: Callable[[BaseSite, str], pl.DataFrame] | None,
) -> pl.DataFrame:
    """Validate a shared or live observation before any cache pruning.

    Returns:
        The complete project membership from the selected source.

    Raises:
        ValueError: The selected project had no membership rows.
    """
    members = (
        reader(site, project)
        if reader is not None
        else collect_project_membership(site, project, now=now)
    )
    if members.is_empty():
        message = "Revision collection requires complete membership."
        raise ValueError(message)
    return members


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
    with collection_run(job, trigger="scheduled") as execution:
        for language, project in PROJECT_DATA_SCOPES:
            if _slice_finished(deadline, should_yield):
                complete = False
                break
            try:
                site = pywikibot.Site(language, "wikipedia")
                members = _revision_members(
                    site,
                    project,
                    now,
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
                        members,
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
                        members,
                        store,
                        should_yield,
                    ),
                    partial(
                        _fill_article_bodies,
                        site,
                        members,
                        store,
                        should_yield,
                    ),
                    partial(_fill_talk_bodies, site, store, should_yield),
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
