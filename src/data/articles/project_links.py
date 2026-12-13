"""Share Wikidata links between the directories and daily reports."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.articles import badges
from data.articles.storage import DEFAULT_ROOT
from data.reports import ReportBundle, ReportResult, ReportStore, report_key
from shared.config import TASK_DEFINITIONS
from shared.project_base import MAX_EXTRA_TITLES
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Callable, Mapping

_LOGGER = logging.getLogger(__name__)
_LIVE = "wikidata-project-links"
_DAILY = "wikidata-daily-comparison"
_LINKS = {"item_id": pl.Int64, "zh_title": pl.String}
_STATES = {
    "zh_title": pl.String,
    "zh_is_redirect": pl.Int64,
    "zh_class": pl.String,
    "zh_importance": pl.String,
}
_SCHEMA = {
    _LIVE: {
        "enwiki": {
            "page_id": pl.Int64,
            "zh_title": pl.String,
            "zh_class": pl.String,
            "zh_is_redirect": pl.Int64,
        },
        "zhwiki": {
            "page_id": pl.Int64,
            "english_title": pl.String,
            "english_grade": pl.String,
        },
        "links": _LINKS,
        "external": {"page_title": pl.String},
    },
    _DAILY: {
        "items": {"item_id": pl.Int64},
        "links": _LINKS,
        "labels": {"item_id": pl.Int64, "label": pl.String},
        "states": _STATES,
        "external": {"page_title": pl.String},
    },
}


def source_time(saved: ReportBundle, wiki: str | None = None) -> dt.datetime:
    """Read a project clock or the latest contributing query clock.

    Returns:
        The selected UTC Replica completion time.

    Raises:
        ValueError: An input clock is absent or malformed.
    """
    metadata = saved.manifest.get("metadata")
    value = saved.manifest.get("calculated_at")
    if wiki is not None:
        value = metadata.get(wiki) if isinstance(metadata, dict) else None
    stamp = parse_utc_timestamp(value)
    if stamp is None:
        message = "Invalid Wikidata query completion time."
        raise ValueError(message)
    return stamp


def _validate(
    key: str, tables: Mapping[str, pl.DataFrame], clocks: object
) -> None:
    """Require unambiguous page, item and title identities.

    Raises:
        ValueError: A projected table is missing or malformed.
    """
    expected = {"enwiki", "zhwiki"}
    if key == _DAILY:
        expected.add("wikidatawiki")
    if (
        tables.keys() != _SCHEMA[key].keys()
        or not isinstance(clocks, dict)
        or clocks.keys() != expected
        or any(parse_utc_timestamp(value) is None for value in clocks.values())
    ):
        message = "Incomplete Wikidata project data."
        raise ValueError(message)
    for name, schema in _SCHEMA[key].items():
        frame = tables[name]
        identity = next(iter(schema))
        if (
            frame.schema != pl.Schema(schema)
            or frame[identity].null_count()
            or frame[identity].n_unique() != frame.height
            or (
                schema[identity] == pl.Int64
                and frame.filter(pl.col(identity) <= 0).height
            )
        ):
            message = f"Inconsistent Wikidata {name} identities."
            raise ValueError(message)


def _read(
    store: ReportStore,
    key: str,
    *,
    previous: bool = False,
    locked: bool = False,
) -> ReportBundle | None:
    """Validate recoverable links before exposing a generation.

    Returns:
        Validated data or a logged recovery request on damage.
    """
    try:
        saved = store.read(key, previous=previous, locked=locked)
        if saved is not None:
            _validate(key, saved.tables, saved.manifest.get("metadata"))
            source_time(saved)
    except FileNotFoundError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning(
            "Wikidata generation %s requires repair.", key, exc_info=True
        )
        return None
    return saved


def capture(
    runtime: Path,
    clocks: dict[str, dt.datetime],
    build: Callable[[], tuple[dt.datetime, dict[str, pl.DataFrame]]],
    *,
    daily: bool = False,
) -> ReportBundle:
    """Install one verified generation after both project queries.

    Returns:
        Current observations or the existing selection for these clocks.

    Raises:
        ValueError: A newer or unrelated generation is already active.
    """
    store = ReportStore(runtime / DEFAULT_ROOT)
    key = _DAILY if daily else _LIVE
    stamps = {wiki: stamp.isoformat() for wiki, stamp in clocks.items()}
    with store.locked(key):
        saved = _read(store, key, locked=True)
        if saved is not None:
            prior = {wiki: source_time(saved, wiki) for wiki in clocks}
            if prior == clocks:
                return saved
            if any(prior[wiki] > clock for wiki, clock in clocks.items()):
                message = "The requested Wikidata generation is stale."
                raise ValueError(message)
        observed_at, tables = build()
        _validate(key, tables, stamps)
        result = ReportResult(
            family=key,
            tables={
                name: frame.sort(frame.columns[0])
                for name, frame in tables.items()
            },
            metadata=stamps,
            calculated_at=observed_at,
        )
        return store.write(
            key,
            result,
            "",
            started_at=max(clocks.values()),
            run_id=uuid4().hex,
            target={"site": "wikidatawiki", "title": key},
            locked=True,
            repair_invalid=True,
        )


def _matching(
    runtime: Path, key: str, wiki: str, observed_at: dt.datetime | None
) -> ReportBundle:
    """Pin the requested cohort across a concurrent generation switch.

    Returns:
        Tables belonging to this exact project query.

    Raises:
        FileNotFoundError: No links match this project capture.
    """
    store = ReportStore(runtime / DEFAULT_ROOT)
    for previous in (False, True):
        saved = _read(store, key, previous=previous)
        if saved is not None and (
            observed_at is None or source_time(saved, wiki) == observed_at
        ):
            return saved
    raise FileNotFoundError(store.selection_path(key))


def counterparts(
    runtime: Path,
    wiki: str,
    *,
    observed_at: dt.datetime | None = None,
    include_redirects: bool = False,
) -> pl.DataFrame:
    """Read every mainspace member and its nullable counterpart.

    Returns:
        Local page IDs, foreign titles and corresponding project grades.

    Raises:
        ValueError: The project has no configured counterpart.
    """
    if wiki not in {"zhwiki", "enwiki"}:
        message = "Unsupported project counterpart."
        raise ValueError(message)
    rows = _matching(runtime, _LIVE, wiki, observed_at).tables[wiki]
    if wiki == "zhwiki":
        return rows
    if not include_redirects:
        # Queries match every sitelink. The directory excludes known
        # redirects, including verified links outside project scope.
        rows = rows.with_columns(
            pl.when(pl.col("zh_is_redirect").ne_missing(1)).then(
                pl.col("zh_title", "zh_class")
            )
        )
    return rows.drop("zh_is_redirect")


def comparison(
    runtime: Path, *, observed_at: dt.datetime
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Select the daily comparison for the English source clock.

    Returns:
        Chinese sitelinks, fallback labels and Chinese page state.
    """
    saved = _matching(runtime, _DAILY, "enwiki", observed_at)
    return (
        saved.tables["links"],
        saved.tables["labels"],
        saved.tables["states"],
    )


def latest_comparison(runtime: Path) -> ReportBundle | None:
    """Read the last complete daily selection, if present.

    Returns:
        The existing comparison for reuse or removed-item coverage.
    """
    return _read(ReportStore(runtime / DEFAULT_ROOT), _DAILY)


def prior_ids(runtime: Path, previous: ReportBundle | None) -> set[int]:
    """Recover identities of removed entries from retained reports.

    Returns:
        Last daily and last reported items for removal summaries.
    """
    items = set(previous.tables["items"]["item_id"]) if previous else set()
    store = ReportStore(runtime / DEFAULT_ROOT)
    for name, title in TASK_DEFINITIONS["enwp_key_articles"].pages.items():
        key = report_key("english-comparisons", "zhwiki", title, variant=name)
        if saved := store.read(key):
            for rows in saved.tables.values():
                if "item_id" in rows.columns:
                    items.update(rows["item_id"].drop_nulls())
    return items


def external_titles(runtime: Path | None = None) -> tuple[str, ...]:
    """Select nonmember Chinese titles to verify in the next base read.

    Returns:
        Bounded database titles, prioritizing daily report subjects.
    """
    root = runtime or Path.cwd()
    store = ReportStore(root / DEFAULT_ROOT)
    titles: dict[str, None] = {}
    if daily := _read(store, _DAILY):
        titles.update(dict.fromkeys(daily.tables["external"]["page_title"]))
    titles.update(dict.fromkeys(badges.external_titles(root)))
    if len(titles) < MAX_EXTRA_TITLES and (live := _read(store, _LIVE)):
        titles.update(dict.fromkeys(live.tables["external"]["page_title"]))
    return tuple(titles)[:MAX_EXTRA_TITLES]
