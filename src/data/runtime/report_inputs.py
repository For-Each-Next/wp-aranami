"""Store typed report inputs in Parquet."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from dataclasses import fields
from typing import TYPE_CHECKING
from uuid import uuid7

import polars as pl

from data.article_changes import OldArticle
from data.assessment_lists import AssessmentList
from data.dyk import DykChanges, PreparedDyk
from data.key_articles import ReportData
from data.new_pages import DailyRecord, LineFacts, PageFacts, PreparedNewPages
from data.pageview_types import PageviewData, RankingData
from data.pexbot import PexBotReport
from data.reports import (
    ReportResult,
    ReportStore,
    is_field_map,
    manifest_section,
)
from data.revision_invalidations import restriction_identity

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_SCHEMA = 2
_RECORDS: dict[str, Callable[..., object]] = {
    record.__name__: record
    for record in (
        AssessmentList,
        DailyRecord,
        DykChanges,
        LineFacts,
        OldArticle,
        PageFacts,
        PageviewData,
        PexBotReport,
        PreparedDyk,
        PreparedNewPages,
        RankingData,
        ReportData,
        ReportResult,
    )
}


def _encode(value: object, tables: dict[str, pl.DataFrame]) -> object:  # ruff: ignore[too-many-return-statements] - One encoding per value type.
    """Replace values with JSON fields and Parquet references.

    Returns:
        The encoded value.

    Raises:
        TypeError: A value cannot be stored in report inputs.
    """
    match value:
        case pl.DataFrame():
            # Prepared views can reference the retained table directly.
            for key, table in tables.items():
                if table is value:
                    return ["table", key]
            key = f"table-{len(tables)}"
            tables[key] = value
            return ["table", key]
        case dt.datetime():
            return ["datetime", value.isoformat()]
        case dt.date():
            return ["date", value.isoformat()]
        case Mapping():
            return [
                "mapping",
                [
                    [_encode(key, tables), _encode(entry, tables)]
                    for key, entry in value.items()
                ],
            ]
        case tuple() | list() | frozenset():
            return [
                type(value).__name__,
                [_encode(entry, tables) for entry in value],
            ]
        case str() | int() | float() | None:
            return value
        case _:
            name = type(value).__name__
            if _RECORDS.get(name) is not type(value):
                message = f"Unsupported report input type: {name}"
                raise TypeError(message)
            return [
                "record",
                name,
                {
                    field.name: _encode(getattr(value, field.name), tables)
                    for field in fields(value)
                },
            ]


def _decode(value: object, tables: Mapping[str, pl.DataFrame]) -> object:  # ruff: ignore[too-many-return-statements] - One decoding per value type.
    """Restore a typed value.

    Returns:
        A record, collection, table, or scalar read from the bundle.
    """
    match value:
        case ["table", key]:
            return tables[key]
        case ["datetime", text]:
            return dt.datetime.fromisoformat(text)
        case ["date", text]:
            return dt.date.fromisoformat(text)
        case ["mapping", entries]:
            return {
                _decode(key, tables): _decode(entry, tables)
                for key, entry in entries
            }
        case [("tuple" | "list" | "frozenset") as name, entries]:
            return {"tuple": tuple, "list": list, "frozenset": frozenset}[
                name
            ](_decode(entry, tables) for entry in entries)
        case ["record", str() as name, values] if is_field_map(values):
            return _RECORDS[name](
                **{
                    key: _decode(entry, tables)
                    for key, entry in values.items()
                },
            )
        case _:
            return value


def _store(runtime: Path) -> ReportStore:
    """Open the input cache.

    Returns:
        A store retaining one complete input generation per report.
    """
    return ReportStore(
        runtime / "cache" / ".toolforge-inputs",
        keep_previous=False,
    )


def save_inputs(
    runtime: Path,
    name: str,
    cycle: dt.datetime,
    value: object,
    *,
    epoch: tuple[int, ...] | None = None,
) -> None:
    """Commit a report's fetched inputs for a single UTC cycle.

    Order by the source cycle and then by the time-ordered attempt ID.
    A caller supplying the initial restriction epoch also covers the
    interval between source collection and encoding.

    Raises:
        RuntimeError: Newer data or a changed visibility restriction
            supersedes these inputs.
    """
    if epoch is None:
        epoch = restriction_identity(runtime)
    tables: dict[str, pl.DataFrame] = {}
    payload = json.dumps(_encode(value, tables), ensure_ascii=False)
    tables["inputs"] = pl.DataFrame({"payload": [payload]})
    if epoch != restriction_identity(runtime):
        message = f"Revision visibility changed while collecting {name}."
        raise RuntimeError(message)
    bundle = _store(runtime).write(
        f"inputs/zhwiki/{name}",
        ReportResult(
            family="report-inputs",
            tables=tables,
            metadata={
                "schema": _SCHEMA,
                "cycle": cycle.isoformat(),
                "epoch": list(epoch),
            },
        ),
        "",
        run_id=uuid7().hex,
        started_at=cycle,
        target={"site": "zhwiki", "title": name},
        repair_invalid=True,
    )
    if not bundle.selected:
        message = f"Superseded {name} inputs for {cycle.isoformat()}."
        raise RuntimeError(message)


def load_inputs(runtime: Path, name: str, cycle: dt.datetime) -> object:
    """Read the selected report inputs.

    Returns:
        Decoded structured observations for the cycle.

    Raises:
        FileNotFoundError: No report inputs are available for the cycle.
    """
    epoch = restriction_identity(runtime)
    bundle = _store(runtime).read(f"inputs/zhwiki/{name}")
    metadata = manifest_section(bundle.manifest, "metadata") if bundle else {}
    if (
        bundle is None
        or metadata.get("schema") != _SCHEMA
        or metadata.get("cycle") != cycle.isoformat()
        or metadata.get("epoch") != list(epoch)
        or epoch != restriction_identity(runtime)
    ):
        message = f"Missing {name} inputs for {cycle.isoformat()}."
        raise FileNotFoundError(message)
    return _decode(json.loads(bundle.tables["inputs"].item()), bundle.tables)
