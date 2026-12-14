"""Collect Video Games project article and talk histories."""

from __future__ import annotations

import datetime as dt
import logging
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass, field
from itertools import islice
from re import fullmatch
from time import time_ns
from typing import TYPE_CHECKING, cast

from data import revision_invalidations
from data.articles import revision_history
from data.collection_leases import collection_lease
from data.project_revision_database import project_article_heads
from shared.sources.project_revision_records import (
    ProjectRevisionUnavailableError,
    read_project_revision_records,
)
from shared.sources.quarry.heads import revision_heads
from shared.sources.quarry.revisions import (
    PROJECT_HISTORY_PAGE_BATCH_SIZE,
    PROJECT_REVISION_BATCH_SIZE,
    project_revision_history,
    project_revision_observations,
)
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.state import STATE_DIRECTORY
lazy from data.revisions import RevisionStore

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping
    from pathlib import Path

    import polars as pl
    from pywikibot.site import BaseSite

    from data.project_revision_archive import ProjectRevisionArchive
    from shared.sources.quarry.revisions import ProjectRevisionObservation

_LOG = logging.getLogger(__name__)
_CHECKPOINT_BYTES = 2 * 1024 * 1024
_SCOPE_BYTES = 4 * 1024 * 1024
_RETRY_LIMIT = 20_000
_RETRY_ENTRY_FIELDS = 2
_RETRY_DELAY_NS = 3600 * 10**9
_SOURCE_BATCH_BYTES = 4 * 1024 * 1024
_MAX_INTEGER = (1 << 63) - 1
_PHASES = 4
_FIELDS = frozenset({"comment", "text", "user"})


class _PausedError(Exception):
    """Leave the active step eligible for resumption."""


@dataclass(slots=True)
class _Progress:
    """Store keyset ranges and exact deferred revision requests."""

    heads: int | None = 0
    history: int | None = 0
    stamp: str = ""
    revision: int = 0
    visibility: int | None = 0
    phase: int = 0
    pending: dict[int, tuple[int, int]] = field(default_factory=dict)

    def sweep_complete(self) -> bool:
        """Return whether all three cursors traversed the scope."""
        return self.heads is self.history is self.visibility is None


def _integer(value: object, *, minimum: int = 0) -> bool:
    """Check the checkpoint integer's type and range.

    Returns:
        Whether the integer meets the lower bound.
    """
    return type(value) is int and minimum <= value <= _MAX_INTEGER


def _load_progress(path: Path) -> _Progress:
    """Load a validated checkpoint without overwriting damaged state.

    Returns:
        Saved cursors and retry queue, or a first-use checkpoint.

    Raises:
        ValueError: The saved cursors or retry entries are invalid.
    """
    try:
        data = read_json_object(path, _CHECKPOINT_BYTES)
    except FileNotFoundError:
        return _Progress()
    pending = data.get("pending")
    phase, stamp, revision = (
        data.get("phase"),
        data.get("stamp"),
        data.get("revision"),
    )
    cursors = [data.get(name) for name in ("heads", "history", "visibility")]
    ranges_valid = all(value is None or _integer(value) for value in cursors)
    phase_valid = type(phase) is int and 0 <= phase < _PHASES
    history_valid = (
        _integer(revision)
        and isinstance(stamp, str)
        and (
            bool(data.get("history"))
            and fullmatch(r"[0-9]{14}", stamp) is not None
            if revision
            else not stamp
        )
    )
    queue_valid = isinstance(pending, dict) and len(pending) <= _RETRY_LIMIT
    if set(data) != set(_Progress.__slots__) or not all((
        ranges_valid,
        phase_valid,
        history_valid,
        queue_valid,
    )):
        message = "Invalid project revision collection checkpoint."
        raise ValueError(message)
    deferred = {}
    for identifier, value in cast("dict", pending).items():
        if (
            fullmatch(r"[1-9][0-9]{0,18}", identifier) is None
            or not _integer(int(identifier), minimum=1)
            or not isinstance(value, list)
            or len(value) != _RETRY_ENTRY_FIELDS
            or not all(_integer(item, minimum=1) for item in value)
        ):
            message = "Invalid deferred project revision request."
            raise ValueError(message)
        deferred[int(identifier)] = tuple(value)
    data["pending"] = deferred
    return _Progress(**cast("dict", data))


def _scope(
    path: Path, heads: Mapping[int, int], progress: _Progress
) -> list[int]:
    """Pin historical pages, dropping members who leave scope.

    Returns:
        Sorted project page IDs for the current historical sweep.

    Raises:
        ValueError: The pinned scope is malformed.
    """
    if progress.history == 0:
        selected = list(heads)
        atomic_json(path, {"page_ids": selected}, max_bytes=_SCOPE_BYTES)
        return selected
    if progress.history is None:
        return []
    data = read_json_object(path, _SCOPE_BYTES)
    selected = data.get("page_ids")
    if (
        not isinstance(selected, list)
        or not all(_integer(page, minimum=1) for page in selected)
        or selected != sorted(set(selected))
    ):
        message = "Invalid project revision history scope."
        raise ValueError(message)
    return [page for page in cast("list[int]", selected) if page in heads]


def _check(should_yield: Callable[[], bool]) -> None:
    """Check the job deadline before starting source or database I/O.

    Raises:
        _PausedError: Work should resume in the next eligible window.
    """
    if should_yield():
        raise _PausedError


def _same_revision(row: dict, observed: ProjectRevisionObservation) -> bool:
    """Compare exact owner and source boundary through one observation.

    Returns:
        Whether the public history still places this edit at that point.
    """
    return (
        row["page_id"] == observed.page_id
        and row.get("parent_id") == observed.parent_id
        and isinstance(row.get("timestamp"), str)
        and dt.datetime.fromisoformat(row["timestamp"]).strftime(
            "%Y%m%d%H%M%S"
        )
        == observed.timestamp
    )


def _same_location(
    previous: dict,
    observed: ProjectRevisionObservation,
) -> bool:
    """Check saved title and ownership against the replica.

    Returns:
        Whether the archived record has the current page identity.
    """
    if (
        not _same_revision(previous, observed)
        or previous.get("namespace") != observed.namespace
        or not isinstance(previous.get("title"), str)
    ):
        return False
    title = previous["title"].replace(" ", "_")
    if observed.namespace:
        title = title.partition(":")[2]
    return title == observed.title


def _source_batches(
    requested: Mapping[int, int],
    observed: Mapping[int, ProjectRevisionObservation],
) -> Iterator[dict[int, int]]:
    """Bound response size without splitting a single revision's slots.

    Yields:
        Exact-ID batches in source history order.
    """
    batch = {}
    size = 0
    for identifier, page in requested.items():
        source = observed.get(identifier)
        length = (source.source_bytes or 0) if source is not None else 0
        if batch and size + length > _SOURCE_BATCH_BYTES:
            yield batch
            batch = {}
            size = 0
        batch[identifier] = page
        size += length
    if batch:
        yield batch


@dataclass(slots=True)
class _Collector:
    """Advance independent history, head and visibility cursors."""

    store: ProjectRevisionArchive
    site: BaseSite
    scope: dict[int, int]
    history_pages: list[int]
    progress: _Progress
    should_yield: Callable[[], bool]
    archive: RevisionStore
    runtime: Path
    head_pages: list[int] = field(init=False)

    def __post_init__(self) -> None:
        """Keep one ordered head inventory for this collection slice."""
        self.head_pages = list(self.scope)

    def _withdraw(
        self,
        previous: Mapping[int, dict],
        changes: Mapping[int, frozenset[str]],
    ) -> None:
        """Purge old evidence before committing restrictions."""
        if not changes:
            return
        runtime, wiki = self.runtime, self.archive.wiki
        articles = set()
        restricted = {}
        talks = {}
        for identifier, fields in changes.items():
            row = previous[identifier]
            owner = row["page_id"]
            if row["namespace"] == 0 and fields.intersection({"text", "user"}):
                articles.add(owner)
                if "text" in fields:
                    restricted[identifier] = owner
            elif row["namespace"] == 1 and "text" in fields:
                talks[identifier] = owner
        for page_id in articles:
            revision_history.discard(runtime, wiki, page_id)
        revision_invalidations.invalidate(
            runtime,
            wiki,
            articles,
            restricted=restricted,
            reset=any("user" in fields for fields in changes.values()),
        )
        revision_invalidations.invalidate_talks(runtime, wiki, talks)

    def _acquire(
        self,
        requested: dict[int, int],
        observed: Mapping[int, ProjectRevisionObservation],
        known: Mapping[int, dict],
        *,
        retry: bool = False,
    ) -> None:
        """Commit exact revisions and retain explicitly deferred bodies.

        Bound each source request by its replica size estimate.
        """
        eligible = {
            identifier: page
            for identifier, page in requested.items()
            if retry or identifier not in self.progress.pending
        }
        for batch in _source_batches(eligible, observed):
            self._commit(batch, observed, known)

    def _fetch(
        self,
        requested: dict[int, int],
        observed: Mapping[int, ProjectRevisionObservation],
        known: Mapping[int, dict],
    ) -> dict[int, dict]:
        """Verify retained bodies and retry only unverified identities.

        Returns:
            Exact verified public observations, including missing IDs.

        Raises:
            ProjectRevisionUnavailableError: The retry queue is full.
            ValueError: Response coverage does not match the request.
        """
        eligible = {
            identifier: page
            for identifier, page in requested.items()
            if identifier in observed
            and "text" not in observed[identifier].hidden_fields
        }
        retained = self.archive.public_file_texts({
            key: page for key, page in eligible.items() if key not in known
        })
        covered = {
            key: page
            for key, page in eligible.items()
            if key in known and known[key]["status"] == "available"
        }
        if covered:
            retained.update({
                key: text
                for key, text in self.archive.mirrored_texts(covered).items()
                if text is not None
            })
        _check(self.should_yield)
        deferred = set()
        records = read_project_revision_records(
            self.site,
            requested,
            retained=retained,
            deferred=deferred,
        )
        if (
            records.keys() | deferred != requested.keys()
            or deferred.intersection(records)
        ):
            message = "Inconsistent project revision response coverage."
            raise ValueError(message)
        for identifier, record in records.items():
            source = observed.get(identifier)
            if (
                source is not None
                and record["status"] != "missing"
                and (
                    not _same_revision(record, source)
                    or not source.hidden_fields.issubset(
                        record["hidden_fields"]
                    )
                )
            ):
                deferred.add(identifier)
        for identifier in deferred:
            records.pop(identifier, None)
            if (
                identifier not in self.progress.pending
                and len(self.progress.pending) >= _RETRY_LIMIT
            ):
                raise ProjectRevisionUnavailableError(identifier)
            self.progress.pending[identifier] = (
                requested[identifier],
                time_ns() + _RETRY_DELAY_NS,
            )
        if deferred:
            _LOG.warning(
                "%s deferred %d unverifiable revisions in a batch of %d.",
                self.store.wiki,
                len(deferred),
                len(requested),
            )
        return records

    def _commit(
        self,
        requested: dict[int, int],
        observed: Mapping[int, ProjectRevisionObservation],
        known: Mapping[int, dict],
    ) -> None:
        """Fetch and persist one batch and its exact pending IDs."""
        _check(self.should_yield)
        records = self._fetch(requested, observed, known)
        self._withdraw(
            known,
            {
                identifier: _FIELDS
                for identifier, record in records.items()
                if record["status"] == "missing"
                and identifier in known
                and known[identifier]["status"] != "missing"
            },
        )
        writes = []
        for identifier, record in records.items():
            if record["status"] == "missing" and identifier in known:
                # Finish a confirmed withdrawal before yielding.
                self.store.restrict(
                    identifier,
                    observed_ns=record["observed_ns"],
                    missing=True,
                )
                self.archive.discard_restricted_legacy(
                    identifier,
                    observed_ns=record["observed_ns"],
                )
                continue
            writes.append(record)
        if writes:
            _check(self.should_yield)
            self.archive.retain_mirrored(writes)
        for identifier in records:
            self.progress.pending.pop(identifier, None)

    def _reconcile(
        self,
        selected: Mapping[int, ProjectRevisionObservation | None],
        observed_ns: int,
        *,
        request_missing: bool = False,
    ) -> None:
        """Reuse complete records and apply stricter observations."""
        if not selected:
            return
        _check(self.should_yield)
        known = (
            self.archive.reconcile_mirrored(selected)
            if request_missing
            else self.store.metadata_many(selected)
        )
        self._withdraw(
            known,
            {
                identifier: changed
                for identifier, source in selected.items()
                if source is not None
                and identifier in known
                and (
                    changed := source.hidden_fields
                    - set(known[identifier]["hidden_fields"])
                )
            },
        )
        observed = {}
        requested = {}
        for identifier, source in selected.items():
            previous = known.get(identifier)
            if source is None:
                if (
                    request_missing
                    and previous is not None
                    and previous["status"] != "missing"
                ):
                    requested[identifier] = previous["page_id"]
                continue
            observed[identifier] = source
            if previous is None or previous["status"] in {
                "missing",
                "damaged",
            }:
                requested[identifier] = source.page_id
            else:
                hidden = _FIELDS.intersection(previous["hidden_fields"])
                restrictions = source.hidden_fields - hidden
                if restrictions:
                    # The associated evidence was withdrawn above.
                    self.store.restrict(
                        identifier,
                        observed_ns=observed_ns,
                        fields=sorted(restrictions),
                    )
                if hidden - source.hidden_fields or not _same_location(
                    previous, source
                ):
                    requested[identifier] = source.page_id
            if "text" in source.hidden_fields:
                self.archive.discard_restricted_legacy(
                    identifier, observed_ns=observed_ns
                )
        self._acquire(requested, observed, known)

    def advance_heads(self) -> None:
        """Refresh one bounded slice of saved project heads."""
        pages = self.head_pages
        start = bisect_right(pages, self.progress.heads or 0)
        selected = pages[start : start + PROJECT_REVISION_BATCH_SIZE]
        if not selected:
            self.progress.heads = None
            return
        _check(self.should_yield)
        observed_ns = time_ns()
        rows = project_revision_observations(
            self.site,
            (self.scope[page] for page in selected),
        )
        self._reconcile(
            {
                identifier: observation
                for page in selected
                if (identifier := self.scope[page]) in rows
                and (observation := rows[identifier]).page_id == page
            },
            observed_ns,
        )
        self.progress.heads = (
            selected[-1] if start + len(selected) < len(pages) else None
        )

    def advance_history(self) -> None:
        """Commit the next history slice before advancing the cursor."""
        progress = self.progress
        pages = self.history_pages
        start = bisect_left(pages, progress.history or 0)
        selected = pages[start : start + PROJECT_HISTORY_PAGE_BATCH_SIZE]
        if not selected:
            progress.history, progress.stamp, progress.revision = None, "", 0
            return
        after = (
            (progress.stamp, progress.revision)
            if selected[0] == progress.history and progress.revision
            else None
        )
        _check(self.should_yield)
        observed_ns = time_ns()
        rows = project_revision_history(self.site, selected, after=after)
        self._reconcile(
            {row.revision_id: row for row in rows},
            observed_ns,
        )
        if len(rows) == PROJECT_REVISION_BATCH_SIZE:
            last = rows[-1]
            progress.history, progress.stamp, progress.revision = (
                last.page_id,
                last.timestamp,
                last.revision_id,
            )
        else:
            next_page = start + len(selected)
            progress.history = (
                pages[next_page] if next_page < len(pages) else None
            )
            progress.stamp, progress.revision = "", 0

    def advance_visibility(self) -> None:
        """Reconcile each known revision even if its page left scope."""
        _check(self.should_yield)
        identifiers = list(
            self.store.known_revisions(
                after=self.progress.visibility or 0,
                limit=PROJECT_REVISION_BATCH_SIZE,
            ),
        )
        if not identifiers:
            self.progress.visibility = None
            return
        _check(self.should_yield)
        observed_ns = time_ns()
        rows = project_revision_observations(self.site, identifiers)
        self._reconcile(
            {identifier: rows.get(identifier) for identifier in identifiers},
            observed_ns,
            request_missing=True,
        )
        self.progress.visibility = (
            identifiers[-1]
            if len(identifiers) == PROJECT_REVISION_BATCH_SIZE
            else None
        )

    def advance_retries(self) -> None:
        """Retry a bounded batch of deferred exact revisions."""
        now = time_ns()
        pending = self.progress.pending
        identifiers = list(
            islice(
                (
                    identifier
                    for identifier, (_, due) in pending.items()
                    if due <= now
                ),
                PROJECT_REVISION_BATCH_SIZE,
            ),
        )
        if not identifiers:
            return
        _check(self.should_yield)
        known = self.store.metadata_many(identifiers)
        _check(self.should_yield)
        observed = project_revision_observations(self.site, identifiers)
        requested = {}
        for identifier in identifiers:
            prior_page, _ = pending[identifier]
            row = observed.get(identifier)
            page = row.page_id if row is not None else prior_page
            if page in self.scope or identifier in known:
                requested[identifier] = page
            else:
                del pending[identifier]
        self._acquire(requested, observed, known, retry=True)


def refresh(  # ruff: ignore[too-many-arguments] - Runtime, deadline and mode are distinct inputs.
    store: ProjectRevisionArchive,
    site: BaseSite,
    members: pl.DataFrame,
    *,
    runtime: Path,
    should_yield: Callable[[], bool],
    historical: bool = True,
    publication_epoch: tuple[int, ...] | None = None,
) -> bool:
    """Advance one resumable, bounded collection slice for a wiki.

    Args:
        store: Configured writable archive for the wiki.
        site: Wiki owning the saved scope and its revisions.
        members: Complete saved or live PageAssessments membership.
        runtime: Toolforge runtime owning leases and checkpoints.
        should_yield: Whether to stop before starting another operation.
        historical: Include all-history and visibility reconciliation.
        publication_epoch: Yield to page recovery between committed
            batches if the maintenance worker observes a restriction.

    Returns:
        Whether the chosen scope and its queued work completed a sweep.

    Raises:
        ExceptionGroup: Some acquisition phases failed and remain due.
        ValueError: The archive, wiki, or saved state disagrees.
    """  # ruff: ignore[docstring-extraneous-exception] - Acquisition failures propagate.
    if should_yield() or members.is_empty():
        return False
    wiki = site.dbName()
    if wiki != store.wiki or wiki not in {"zhwiki", "enwiki"}:
        message = "Project revision collection requires a configured wiki."
        raise ValueError(message)
    name = f"project-revisions-{wiki}"
    with collection_lease(runtime, name) as acquired:
        if not acquired:
            return False
        path = runtime / STATE_DIRECTORY / f"{name}.json"
        progress = _load_progress(path)
        if progress.sweep_complete():
            progress = _Progress(pending=progress.pending)
        elif not historical and progress.heads is None:
            progress.heads = 0
        heads = project_article_heads(members)
        pages = (
            _scope(path.with_suffix(".scope.json"), heads, progress)
            if historical
            else []
        )
        archive = RevisionStore.for_wiki(runtime, wiki)
        archive.project_archive = store
        archive.drain_invalidations()
        collector = _Collector(
            store,
            site,
            heads,
            pages,
            progress,
            should_yield,
            archive,
            runtime,
        )
        with revision_heads(
            lambda requested: (
                members
                if requested == wiki and "talk_deleted" in members.columns
                else None
            ),
        ):
            try:
                return _advance(
                    path,
                    collector,
                    historical=historical,
                    publication_epoch=publication_epoch,
                )
            finally:
                archive.drain_invalidations()


def _advance(
    path: Path,
    collector: _Collector,
    *,
    historical: bool,
    publication_epoch: tuple[int, ...] | None,
) -> bool:
    """Checkpoint successful slices and retain independent failures.

    Returns:
        Whether the selected phases finished without pending revisions.

    Raises:
        ExceptionGroup: Failed phases remain eligible for retry.
    """
    progress = collector.progress
    actions = (
        collector.advance_heads,
        collector.advance_history,
        collector.advance_visibility,
        collector.advance_retries,
    )
    failures = []
    failed_phases = set()
    while not collector.should_yield():
        # Finish withdrawal and the archive commit before yielding.
        if (
            publication_epoch is not None
            and revision_invalidations.restriction_identity(collector.runtime)
            != publication_epoch
        ):
            break
        now = time_ns()
        due = (
            progress.heads is not None,
            historical and progress.history is not None,
            historical and progress.visibility is not None,
            historical
            and any(due <= now for _, due in progress.pending.values()),
        )
        phase = next(
            (
                current
                for offset in range(_PHASES)
                if due[current := (progress.phase + offset) % _PHASES]
                and current not in failed_phases
            ),
            None,
        )
        if phase is None:
            break
        progress.phase = (phase + 1) % _PHASES
        try:
            actions[phase]()
        except _PausedError:
            break
        except Exception as error:  # ruff: ignore[blind-except] - Other phases can still finish.
            failures.append(error)
            failed_phases.add(phase)
        finally:
            atomic_json(path, asdict(progress), max_bytes=_CHECKPOINT_BYTES)
    if failures:
        message = "Project revision collection will retry incomplete phases."
        raise ExceptionGroup(message, failures)
    if not historical:
        return progress.heads is None
    return progress.sweep_complete() and not progress.pending
