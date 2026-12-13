"""Publish and read immutable, bounded Article List query tables."""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, TypeIs
from uuid import uuid4
from zlib import crc32

import polars as pl

from shared.article_query import PROJECTS, RELATION_BATCH_SIZE
from shared.support.cache import ParquetCache
from shared.support.files import (
    atomic_json,
    exclusive_file_lock,
    read_json_object,
    sync_directory,
)
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

DIRECTORY = "data/parsed/article-query"
MAX_EDGE_ROWS = 1_600_000
_LOG = logging.getLogger(__name__)
_BUCKETS = 32
_BUCKETED = ("link", "tl", "backlink", "titles")
_CATEGORY_BATCH = RELATION_BATCH_SIZE // 4

_GENERATION = re.compile(r"[0-9a-f]{32}")
_FORMAT = 2
_MANIFEST_BYTES = 4096
_EDGE = {"page_id": pl.Int64, "key": pl.String}
_SUBJECTS = {
    "article_id": pl.Int64,
    "page_id": pl.Int64,
    "talk_id": pl.Int64,
    "title": pl.String,
    "known": pl.Boolean,
}
SCHEMAS = {
    "subjects": _SUBJECTS,
    "counterparts": _SUBJECTS,
    "plan": {
        "page_id": pl.Int64,
        "revision": pl.Int64,
        "assessment_revision": pl.Int64,
        "touched": pl.Datetime("us", "UTC"),
        "key": pl.String,
        "checked_at": pl.Datetime("us", "UTC"),
        "changed": pl.Boolean,
        "retry_size": pl.UInt16,
    },
    "parents": {"child": pl.String, "key": pl.String},
    "category_ids": {"key": pl.String, "page_id": pl.Int64},
    "assessment": {
        "page_id": pl.Int64,
        "project": pl.String,
        "grade": pl.String,
        "importance": pl.String,
    },
    "projects": {"project": pl.String},
    "cat": {**_EDGE, "depth": pl.UInt8},
    "tl": _EDGE,
    "link": _EDGE,
    "backlink": {**_EDGE, "via_redirect": pl.Boolean},
    "coverage": {"page_id": pl.Int64, "kind": pl.String, "depth": pl.UInt8},
    "complete_keys": {"kind": pl.String, "key": pl.String},
    "titles": {"key": pl.String, "page_id": pl.Int64, "redirect": pl.String},
    "variants": {"key": pl.String, "target": pl.String},
}
_FILES = {
    f"{site}-{name}": schema
    for site in PROJECTS
    for name, schema in {
        **SCHEMAS,
        "redirects": {"key": pl.String, "redirect": pl.String},
    }.items()
}


def _table(name: str) -> ParquetCache:
    """Select the cache contract for a partition.

    Returns:
        A bounded reader and writer for the declared table schema.
    """
    return ParquetCache(
        schema=_FILES[name],
        contract=f"article-query:{_FORMAT}:{name}",
        reuse=True,
        max_bytes=(192 if name.endswith("-cat") else 128) * 1024 * 1024,
        max_rows=(2 if name.endswith("-cat") else 1) * MAX_EDGE_ROWS,
        observe=False,
    )


class DamagedIndexError(ValueError):
    """Reject an incomplete or malformed local query generation."""


def _read(key: str, path: Path) -> pl.DataFrame:
    try:
        return _table(key).read_required(path)
    except FileNotFoundError, ValueError:
        message = f"Damaged relationship partition {path.name}."
        raise DamagedIndexError(message) from None


def _manifest(path: Path) -> dict:
    """Read and validate a published generation manifest.

    Returns:
        A manifest whose generation names are safe to use as paths.

    Raises:
        DamagedIndexError: The manifest or its clocks are invalid.
    """
    message = "Invalid Article List query generation."
    try:
        value = read_json_object(path, _MANIFEST_BYTES)
    except ValueError as exc:
        raise DamagedIndexError(message) from exc
    generation = value.get("generation")
    previous = value.get("previous")
    observed = value.get("observed_at")
    invalid_generation = (
        value.get("schema") != _FORMAT
        or not isinstance(generation, str)
        or not _GENERATION.fullmatch(generation)
    )
    invalid_previous = previous is not None and (
        not isinstance(previous, str)
        or not _GENERATION.fullmatch(previous)
        or previous == generation
    )
    if (
        invalid_generation
        or invalid_previous
        or not isinstance(observed, dict)
        or observed.keys() != PROJECTS.keys()
        or any(
            parse_utc_timestamp(stamp) is None for stamp in observed.values()
        )
    ):
        raise DamagedIndexError(message)
    return value


def _bucket(key: str) -> int:
    """Return the durable bucket for a normalized title key."""
    return crc32(key.encode("utf-8")) % _BUCKETS


@dataclass(frozen=True, slots=True)
class RelationChanges:
    """Replace selected source IDs or merge observed target titles."""

    rows: pl.DataFrame
    retained: pl.DataFrame
    refreshed_keys: tuple[str, ...] = ()


type Partition = tuple[str, str, pl.DataFrame | RelationChanges]


@dataclass(frozen=True, slots=True)
class QueryIndex:
    """Hold one selected generation for an entire evaluation."""

    directory: Path
    generation: str
    observed_at: str
    subject_site: str

    def read(self, site: str, name: str) -> pl.DataFrame:
        """Read one partition from this exact generation.

        Returns:
            The validated table for the requested site and relationship.
        """
        if name == "subjects" and site != self.subject_site:
            name = "counterparts"
        key = f"{site}-{name}"
        if name in _BUCKETED:
            return self.lookup(site, name)
        return _read(key, self.directory / f"{key}.parquet")

    def lookup(
        self, site: str, name: str, keys: set[str] | None = None
    ) -> pl.DataFrame:
        """Read only the title buckets a predicate needs.

        Returns:
            Exact matches or the entire partition for a broad filter.
        """
        key = f"{site}-{name}"
        table = _table(key)
        slots = (
            set(range(_BUCKETS))
            if keys is None
            else {_bucket(value) for value in keys}
        )
        frames = []
        for slot in sorted(slots):
            frame = _read(key, self.directory / f"{key}-{slot}.parquet")
            if keys is not None:
                frame = frame.filter(pl.col("key").is_in(list(keys)))
            frames.append(frame)
        return (
            pl.concat(frames) if frames else pl.DataFrame(schema=table.schema)
        )


def load(
    runtime: Path, generation: str | None = None, *, subject_site: str = "zh"
) -> QueryIndex | None:
    """Select the latest saved query index or its retained predecessor.

    Returns:
        A complete selected generation, or none before collection.

    Raises:
        LookupError: The requested generation has expired.
    """
    root = runtime / DIRECTORY
    try:
        selected = _manifest(root / "current.json")
    except FileNotFoundError:
        if generation is None:
            return None
        raise LookupError(generation) from None
    current = selected["generation"]
    if generation is None or generation == current:
        return QueryIndex(
            root / current,
            current,
            selected["observed_at"][subject_site],
            subject_site,
        )
    if generation != selected.get("previous"):
        raise LookupError(generation)
    previous = _manifest(root / generation / "manifest.json")
    if previous["generation"] != generation:
        raise LookupError(generation)
    return QueryIndex(
        root / generation,
        generation,
        previous["observed_at"][subject_site],
        subject_site,
    )


def relation_scope(runtime: Path, wiki: str) -> tuple[int, ...]:
    """Select changed inputs, unseen pages and older dependencies.

    Returns:
        IDs for the next bounded slice in the base Replica query.
    """
    site = wiki.removesuffix("wiki")
    try:
        current = load(runtime, subject_site=site)
        if current is None:
            return ()
        plan = current.read(site, "plan")
    except OSError, ValueError:
        _LOG.exception("Could not load relationship coverage on %s.", wiki)
        return ()
    # Bisect truncated groups before returning to the rolling scan.
    retries = plan.filter(pl.col("retry_size") > 0)
    if not retries.is_empty():
        limit = min(retries["retry_size"].to_list())
        return tuple(
            retries.sort("retry_size", "page_id").head(limit)["page_id"]
        )
    pending = plan.sort("checked_at", "page_id")
    categories = pl.col("key").str.starts_with("14:")
    selected = pending.filter(categories).head(_CATEGORY_BATCH)
    pages = pending.filter(~categories)
    capacity = RELATION_BATCH_SIZE - selected.height
    # Leave space for unseen pages even after broad template changes.
    changed = pages.filter(pl.col("changed")).head(capacity // 2)
    others = pages.join(
        changed, on="page_id", how="anti", maintain_order="left"
    ).head(capacity - changed.height)
    return tuple(pl.concat([changed, others, selected])["page_id"])


def _slotted(rows: pl.DataFrame) -> pl.DataFrame:
    return rows.with_columns(
        pl.Series(
            "bucket", (_bucket(value) for value in rows["key"]), dtype=pl.UInt8
        )
    )


def _merge(
    key: str,
    old: pl.DataFrame,
    fresh: pl.DataFrame,
    retained: pl.DataFrame,
    active: list[pl.DataFrame],
) -> pl.DataFrame:
    if key.endswith("-titles"):
        # Drop obsolete title evidence with the last outgoing reference.
        live = pl.concat([*active, retained]).unique()
        return (
            old
            .join(live, on="key", how="semi")
            .join(fresh.select("key"), on="key", how="anti")
            .vstack(fresh)
        )
    return old.join(retained, on="page_id", how="semi").vstack(fresh)


def _write_buckets(
    stage: Path,
    current: QueryIndex | None,
    site: str,
    updates: dict[str, pl.DataFrame | RelationChanges],
) -> None:
    """Keep active edges and their title evidence in bounded buckets.

    Write new rows for observed sources, retain unchanged inputs and
    reuse identical files. Merge one title bucket at a time so peak
    memory depends on a partition rather than the complete graph.
    """
    rows = {
        name: _slotted(
            update.rows if isinstance(update, RelationChanges) else update
        )
        for name, update in updates.items()
    }
    empties = {}
    redirects = []
    titles = updates["titles"]
    categories = (
        _slotted(titles.retained)
        if isinstance(titles, RelationChanges)
        else None
    )
    for slot in range(_BUCKETS):
        active = []
        for name in _BUCKETED:
            key = f"{site}-{name}"
            update = updates[name]
            path = stage / f"{key}-{slot}.parquet"
            selected = (
                rows[name].filter(pl.col("bucket") == slot).drop("bucket")
            )
            previous = None
            if current is not None and isinstance(update, RelationChanges):
                prior = current.directory / path.name
                previous = _read(key, prior)
                eligible = (
                    previous.filter(
                        ~pl.col("key").is_in(update.refreshed_keys)
                    )
                    if update.refreshed_keys
                    else previous
                )
                retained = (
                    categories.filter(pl.col("bucket") == slot).drop("bucket")
                    if name == "titles" and categories is not None
                    else update.retained
                )
                selected = _merge(key, eligible, selected, retained, active)
            if name == "titles":
                redirects.append(
                    selected.drop_nulls("redirect").select("key", "redirect")
                )
            else:
                active.append(selected.select("key"))
            if previous is not None and selected.equals(previous):
                path.hardlink_to(prior)
            elif selected.is_empty() and name in empties:
                path.hardlink_to(empties[name])
            else:
                _table(key).write(path, selected)
                if selected.is_empty():
                    empties[name] = path
    key = f"{site}-redirects"
    _table(key).write(stage / f"{key}.parquet", pl.concat(redirects))


def _write_partitions(
    stage: Path,
    current: QueryIndex | None,
    partitions: Iterable[Partition],
) -> bool:
    """Stage ordinary tables and retain only public predecessor data.

    Returns:
        Whether the previous generation still names public sources.

    Raises:
        ValueError: The partition set is incomplete or duplicated.
    """
    written = set()
    pending = {site: {} for site in PROJECTS}
    retain = current is not None
    for site, name, frame in partitions:
        key = f"{site}-{name}"
        if key in written or key not in _FILES:
            message = "Unknown or duplicate Article List query partition."
            raise ValueError(message)
        if name in _BUCKETED:
            pending[site][name] = frame
        elif isinstance(frame, RelationChanges):
            message = "A complete directory partition is required."
            raise ValueError(message)
        else:
            if name == "plan" and retain and current is not None:
                previous = current.read(site, "plan")
                missing = previous.filter(
                    ~pl.col("key").str.starts_with("14:")
                ).join(frame, on="page_id", how="anti")
                retain = missing.is_empty()
            _table(key).write(stage / f"{key}.parquet", frame)
        written.add(key)
    required = {key for key in _FILES if not key.endswith("-redirects")}
    if written != required:
        message = "Incomplete Article List query index."
        raise ValueError(message)
    for site, updates in pending.items():
        _write_buckets(stage, current, site, updates)
    return retain


type Builder = Callable[[QueryIndex | None], Iterable[Partition]]


def _is_builder(partitions: Iterable[Partition] | Builder) -> TypeIs[Builder]:
    return callable(partitions)


def publish(
    runtime: Path,
    observed_at: dt.datetime,
    partitions: Iterable[Partition] | Builder,
    *,
    english_observed_at: dt.datetime,
) -> None:
    """Stage, validate and atomically publish one complete query index.

    The writer lease protects generation selection. A failed stage
    retains the last published observations for existing readers.

    Raises:
        OSError: The index directory is unsafe or could not be written.
        ValueError: A required partition is missing or repeated.
        DamagedIndexError: The previous generation needs a builder.
    """
    root = runtime / DIRECTORY
    if root.is_symlink() or root.parent.is_symlink():
        message = "The query cache requires regular directories."
        raise OSError(message)
    root.mkdir(parents=True, exist_ok=True)
    stamps = {"zh": observed_at, "en": english_observed_at}
    if any(stamp.utcoffset() is None for stamp in stamps.values()):
        message = "A query index requires aware Replica completion times."
        raise ValueError(message)
    with exclusive_file_lock(root / ".lock"):
        try:
            _install(
                root,
                stamps,
                partitions,
                _manifest(root / "current.json")
                if (root / "current.json").exists()
                else None,
            )
        except DamagedIndexError:
            if not callable(partitions):
                raise
            _LOG.exception("Rebuilding the damaged directory index.")
            _install(root, stamps, partitions, None)


def _install(
    root: Path,
    stamps: dict[str, dt.datetime],
    partitions: Iterable[Partition] | Builder,
    selected: dict | None,
) -> None:
    for abandoned in root.glob("stage-*"):
        if abandoned.is_dir() and not abandoned.is_symlink():
            rmtree(abandoned, ignore_errors=True)
    current = None
    if selected is not None:
        if any(
            stamp <= dt.datetime.fromisoformat(selected["observed_at"][site])
            for site, stamp in stamps.items()
        ):
            return
        generation = selected["generation"]
        current = QueryIndex(
            root / generation, generation, selected["observed_at"]["zh"], "zh"
        )
    generation = uuid4().hex
    manifest = {
        "schema": _FORMAT,
        "generation": generation,
        "previous": current.generation if current is not None else None,
        "observed_at": {
            site: stamp.astimezone(dt.UTC).isoformat()
            for site, stamp in stamps.items()
        },
    }
    with TemporaryDirectory(prefix="stage-", dir=root) as temporary:
        stage = Path(temporary) / generation
        stage.mkdir()
        supplied = (
            partitions(current) if _is_builder(partitions) else partitions
        )
        if not _write_partitions(stage, current, supplied):
            manifest["previous"] = None
        atomic_json(
            stage / "manifest.json",
            manifest,
            max_bytes=_MANIFEST_BYTES,
        )
        stage.rename(root / generation)
        sync_directory(root)
        atomic_json(root / "current.json", manifest, max_bytes=_MANIFEST_BYTES)
    for path in root.iterdir():
        if (
            _GENERATION.fullmatch(path.name)
            and path.name not in {generation, manifest["previous"]}
            and path.is_dir()
            and not path.is_symlink()
        ):
            rmtree(path, ignore_errors=True)
