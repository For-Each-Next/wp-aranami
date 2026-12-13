"""Validate the shard heartbeat returned with the project rows."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from sqlalchemy import Column, MetaData, Table, select

from shared.sources.quarry.tables import StringDecoder

if TYPE_CHECKING:
    import polars as pl
    from sqlalchemy.sql import Select

_HEARTBEAT = Table(
    "heartbeat",
    MetaData(),
    Column("shard", StringDecoder),
    Column("last_updated", StringDecoder),
    schema="heartbeat_p",
)


class ReplicaBehindBoundaryError(RuntimeError):
    """Indicate that replication has not reached midnight."""


def heartbeat_rows() -> Select:
    """Read each shard heartbeat inside the project statement.

    Returns:
        A small selection from the local replica host.
    """
    return select(_HEARTBEAT.c.last_updated)


def _timestamp(value: str) -> dt.datetime:
    """Treat unqualified heartbeat times as UTC.

    Returns:
        The heartbeat instant, preserving an explicit offset.
    """
    parsed = dt.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def validate_heartbeat(
    database: str, boundary: dt.date, rows: pl.DataFrame
) -> None:
    """Require replication through the completed UTC day.

    Raises:
        ReplicaBehindBoundaryError: Replication is missing or behind.
    """
    cutoff = dt.datetime.combine(boundary, dt.time(), dt.UTC)
    if rows.is_empty() or any(
        not value or _timestamp(value) < cutoff
        for value in rows["last_updated"]
    ):
        message = (
            f"{database} has not replicated through {cutoff.isoformat()}."
        )
        raise ReplicaBehindBoundaryError(message)
