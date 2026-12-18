"""Recount public main-slot wikitext in the project archives."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import deque
from hashlib import sha256
from typing import TYPE_CHECKING

lazy import polars as pl
lazy import pywikibot

from data.collection_leases import collection_lease
from data.project_revision_database import database_name, for_wiki
from shared.config import PROJECT_DATA_SCOPES
from shared.identity import configure_pywikibot
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.state import STATE_DIRECTORY
lazy from data.articles import prose_measurements as store
lazy from data.revision_invalidations import restriction_identity
lazy from tasks import prose

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from pywikibot.site import BaseSite

    from data.project_revision_archive import ProjectRevisionArchive

_LOG = logging.getLogger(__name__)
_LEASE = "prose-history"
_CHECKPOINT = STATE_DIRECTORY / f"{_LEASE}.json"
_WIKIS = sorted(f"{language}wiki" for language, _ in PROJECT_DATA_SCOPES)
_MAX_RECORD_BYTES = 4096
_MAX_ID = (1 << 63) - 1
_CATALOG_ROWS = 500
_BODY_ROWS = 50
_BODY_BYTES = 8 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")
_COUNTS = ("measured", "unavailable", "unmeasurable", "out_of_scope")


def _admitted() -> bool:
    """Return whether UTC leaves enough time before midnight."""
    return dt.time(0, 2) <= dt.datetime.now(dt.UTC).time() < dt.time(23, 52)


def _archive_key(runtime: Path) -> str | None:
    """Return the private catalogue identity without opening it."""
    database = database_name(runtime)
    return sha256(database.encode()).hexdigest() if database else None


def _valid_digest(value: object) -> bool:
    """Return whether a checkpoint identity is a canonical digest."""
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _valid_window(window: object) -> bool:
    """Return whether the counters describe a scanned prefix."""
    numbers = ("after", "through", *_COUNTS)
    return (
        isinstance(window, dict)
        and set(window) == {"contract", *numbers}
        and _valid_digest(window["contract"])
        and all(
            type(window[name]) is int and 0 <= window[name] <= _MAX_ID
            for name in numbers
        )
        and sum(window[name] for name in _COUNTS) <= window["after"]
        and window["after"] <= window["through"]
    )


def _read(runtime: Path) -> dict | None:
    """Load a complete checkpoint without consulting the source archive.

    Returns:
        The validated checkpoint, or none before activation.

    Raises:
        ValueError: The checkpoint does not match the on-disk contract.
    """
    try:
        record = read_json_object(runtime / _CHECKPOINT, _MAX_RECORD_BYTES)
    except FileNotFoundError:
        return None
    schema = record.get("schema")
    valid_header = (
        type(schema) is int
        and schema == 1
        and _valid_digest(record.get("archive"))
        and record.get("next_wiki") in _WIKIS
    )
    wikis = record.get("wikis")
    if (
        set(record) != {"schema", "archive", "wikis", "next_wiki"}
        or not valid_header
        or not isinstance(wikis, dict)
        or set(wikis) != set(_WIKIS)
        or not all(map(_valid_window, wikis.values()))
    ):
        message = "Invalid prose history checkpoint."
        raise ValueError(message)
    return record


def _save(runtime: Path, record: dict) -> None:
    """Publish progress after its measurements have been committed."""
    path = runtime / _CHECKPOINT
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, record, max_bytes=_MAX_RECORD_BYTES)


def _compatible(runtime: Path, record: dict) -> bool:
    """Return whether the active archive and parser match the pass."""
    return record["archive"] == _archive_key(runtime) and all(
        window["contract"] == prose.contract(wiki)
        for wiki, window in record["wikis"].items()
    )


def _waiting(record: dict) -> list[str]:
    """Return unfinished wikis in their saved scheduling order."""
    return [
        wiki
        for wiki in sorted(
            _WIKIS, key=lambda name: name != record["next_wiki"]
        )
        if record["wikis"][wiki]["after"] < record["wikis"][wiki]["through"]
    ]


def _reported(runtime: Path, record: dict) -> dict:
    """Return counters without the private archive key."""
    return {
        "compatible": _compatible(runtime, record),
        "wikis": record["wikis"],
    }


def status(runtime: Path) -> dict | None:
    """Report progress without opening the archive or starting work.

    Returns:
        Compatibility and per-wiki counters, or none before activation.
    """
    record = _read(runtime)
    return _reported(runtime, record) if record is not None else None


def _pin(runtime: Path, archive_key: str) -> dict:
    """Capture both catalog ceilings for the selected parser.

    Returns:
        A fresh checkpoint for an explicitly requested pass.

    Raises:
        RuntimeError: The archive selection or admission window changed.
    """
    wikis = {}
    for wiki in _WIKIS:
        archive = for_wiki(runtime, wiki)
        if archive is None or not _admitted():
            message = "The prose history archive or UTC window changed."
            raise RuntimeError(message)
        wikis[wiki] = {
            "contract": prose.contract(wiki),
            "through": archive.revision_high_watermark(),
            "after": 0,
            **dict.fromkeys(_COUNTS, 0),
        }
    if archive_key != _archive_key(runtime) or not _admitted():
        message = "The prose history archive or UTC window changed."
        raise RuntimeError(message)
    return {
        "schema": 1,
        "archive": archive_key,
        "next_wiki": _WIKIS[0],
        "wikis": wikis,
    }


def start(runtime: Path) -> dict:
    """Authorize idle maintenance to scan the configured public archive.

    Returns:
        Operational counters from the compatible checkpoint.

    Raises:
        RuntimeError: Another process owns the pass or midnight is near.
        ValueError: The configured archive is absent or was replaced.
    """
    if not _admitted():
        message = "Start prose history outside the UTC midnight window."
        raise RuntimeError(message)
    with collection_lease(runtime, _LEASE) as acquired:
        if not acquired:
            message = "The prose history pass is already running."
            raise RuntimeError(message)
        archive_key = _archive_key(runtime)
        record = _read(runtime)
        if archive_key is None or (
            record is not None and record["archive"] != archive_key
        ):
            message = "Prose history requires its selected revision archive."
            raise ValueError(message)
        if record is None or not _compatible(runtime, record):
            record = _pin(runtime, archive_key)
            _save(runtime, record)
        return _reported(runtime, record)


def pending(runtime: Path) -> bool:
    """Return whether idle maintenance can resume an activated scan."""
    if not _admitted():
        return False
    try:
        record = _read(runtime)
        return bool(
            record and _waiting(record) and _compatible(runtime, record)
        )
    except OSError, ValueError, RecursionError:
        _LOG.warning("Cannot read the prose history checkpoint.")
        return False


def _eligible(row: dict) -> bool:
    """Return whether a record holds public article wikitext."""
    return (
        row["namespace"] == 0
        and row["status"] == "available"
        and row["slots"]["main"]["model"] == "wikitext"
    )


def _batches(
    headers: list[dict], needed: set[int]
) -> Iterator[tuple[list[dict], list[int]]]:
    """Bound source requests while preserving the catalogue prefix.

    Yields:
        Header groups and the exact IDs to decode for each group. One
        large revision can occupy its own group.
    """
    group: list[dict] = []
    identifiers: list[int] = []
    size = 0
    for row in headers:
        revision = row["revision_id"]
        if revision in needed:
            length = sum(
                slot["size"]
                for slot in row["slots"].values()
                if slot["status"] == "available"
            )
            if identifiers and (
                len(identifiers) >= _BODY_ROWS or size + length > _BODY_BYTES
            ):
                yield group, identifiers
                group, identifiers, size = [], [], 0
            identifiers.append(revision)
            size += length
        group.append(row)
    if group:
        yield group, identifiers


def _measure_group(
    site: BaseSite,
    headers: list[dict],
    bodies: dict[int, dict],
    contract: str,
    result: dict[str, int],
) -> Iterator[dict]:
    """Measure eligible bodies and count the verified statuses.

    Yields:
        New measurements for the bounded catalogue prefix.

    Raises:
        ValueError: A selected public source changed during the read.
    """
    now = dt.datetime.now(dt.UTC)
    measured = {}
    for row in headers:
        revision = row["revision_id"]
        if row["namespace"] != 0:
            result["out_of_scope"] += 1
        elif row["status"] != "available":
            result["unavailable"] += 1
        elif not _eligible(row):
            result["out_of_scope"] += 1
        elif revision not in bodies:
            result["measured"] += 1  # Already retained with this contract.
        else:
            body = bodies[revision]
            if not _eligible(body) or body["page_id"] != row["page_id"]:
                message = "A prose history source changed while being read."
                raise ValueError(message)
            text = body["slots"]["main"]["text"]
            if text not in measured:
                try:
                    measured[text] = prose.measure(site, text)
                except RecursionError, ValueError:
                    measured[text] = None
            if counts := measured[text]:
                result["measured"] += 1
                yield {
                    "page_id": row["page_id"],
                    "article_revision_id": revision,
                    "measurement_contract": contract,
                    "measured_at": now,
                    "attempted_at": now,
                    **counts,
                }
            else:
                result["unmeasurable"] += 1
        result["after"] = revision


def _scan(
    runtime: Path,
    archive: ProjectRevisionArchive,
    site: BaseSite,
    window: dict,
    should_yield: Callable[[], bool],
) -> dict | None:
    """Measure one catalogue page and commit its completed prefix.

    Returns:
        The new counters, or none when the collection must defer.

    Raises:
        ValueError: An exact source disappeared during collection.
    """
    epoch = restriction_identity(runtime)
    headers = archive.revision_metadata_window(
        after=window["after"], through=window["through"], limit=_CATALOG_ROWS
    )
    contract = window["contract"]
    selected = pl.DataFrame(
        [
            (row["page_id"], row["revision_id"], contract)
            for row in headers
            if _eligible(row)
        ],
        schema={name: store.SCHEMA[name] for name in store.MEASURE_KEY},
        orient="row",
    )
    saved = store.matching(runtime, selected, wiki=archive.wiki)
    needed = set(selected["article_revision_id"]) - set(
        saved["article_revision_id"]
    )
    observations = []
    result = window.copy()
    for group, identifiers in _batches(headers, needed):
        if (
            should_yield()
            or not _admitted()
            or restriction_identity(runtime) != epoch
        ):
            break
        bodies = archive.read_many(identifiers)
        if bodies.keys() != set(identifiers):
            message = "A selected prose history source disappeared."
            raise ValueError(message)
        observations.extend(
            _measure_group(site, group, bodies, contract, result)
        )
    else:
        if len(headers) < _CATALOG_ROWS:
            result["after"] = window["through"]
    if result == window or restriction_identity(runtime) != epoch:
        return None
    if observations:
        store.retain(
            runtime,
            pl.DataFrame(observations, schema=store.SCHEMA),
            wiki=archive.wiki,
            epoch=epoch,
        )
    return result if restriction_identity(runtime) == epoch else None


def _advance(runtime: Path, should_yield: Callable[[], bool]) -> None:
    """Run bounded catalogue pages under the historical pass lease."""
    record = _read(runtime)
    if record is None or not _compatible(runtime, record):
        return
    queue = deque(_waiting(record))
    if len(queue) > 1:
        record["next_wiki"] = queue[1]
        _save(runtime, record)
    configure_pywikibot()
    while queue and not should_yield() and _admitted():
        wiki = queue.popleft()
        window = record["wikis"][wiki]
        if record["archive"] != _archive_key(runtime):
            return
        with collection_lease(runtime, f"project-revisions-{wiki}") as owned:
            if not owned:
                continue
            try:
                archive = for_wiki(runtime, wiki)
                if archive is None:
                    return
                result = _scan(
                    runtime,
                    archive,
                    pywikibot.Site(wiki.removesuffix("wiki"), "wikipedia"),
                    window,
                    should_yield,
                )
            except Exception as error:  # ruff: ignore[blind-except] - Do not block the other wiki.
                _LOG.warning(
                    "Prose history for %s will retry (%s).",
                    wiki,
                    type(error).__name__,
                )
                continue
            if result is not None:
                record["wikis"][wiki] = result
                _save(runtime, record)
                if result["after"] < result["through"]:
                    queue.append(wiki)


def advance(runtime: Path, *, should_yield: Callable[[], bool]) -> None:
    """Advance an authorized pass alongside ordinary collection."""
    try:
        if pending(runtime) and not should_yield():
            with collection_lease(runtime, _LEASE) as acquired:
                if acquired:
                    _advance(runtime, should_yield)
    except Exception as error:  # ruff: ignore[blind-except] - Keep ordinary collection independent.
        _LOG.warning(
            "Prose history pass will retry (%s).", type(error).__name__
        )
