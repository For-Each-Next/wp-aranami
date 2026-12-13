"""Collect read-only Wikimedia Wiki Replica queries into Polars frames.

Use :class:`Replica` to bind a SQLAlchemy ``select()`` statement to a
Wiki Replica database. The resulting :class:`QueryFrame` defers the
query until ``collect()``, returning an eager Polars frame.

Examples:
    >>> from shared.sources.quarry import QueryFrame, Replica
    >>> from shared.sources.quarry.tables import Page
    >>> from sqlalchemy import select
    >>> frame = Replica("zhwiki").query(
    ...     select(Page.page_id, Page.page_title),
    ... )
    >>> isinstance(frame, QueryFrame)
    True
"""

from __future__ import annotations

__all__ = ("QueryFrame", "Replica")

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Self

import polars as pl
from polars import DataType
from polars.datatypes import DataTypeClass
from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.sql.schema import Table
from sqlalchemy.sql.selectable import CompoundSelect, Select
from sqlalchemy.sql.visitors import iterate

from shared.support.activity import report_activity

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pywikibot.site import BaseSite

    from shared.support.activity import SourcePurpose, SourceScope

type PolarsDataType = DataTypeClass | DataType
type ReplicaStatement = Select[Any] | CompoundSelect[Any]

_FETCH_ROWS = 8192
# Reserve the rest of the worker allocation for decoding and validation.
_MAX_STREAM_BYTES = 512 * 1024 * 1024
_CONNECTION_RECYCLE_SECONDS = 10 * 60
_CREDENTIALS_FILE: Final = Path(".my.cnf")


@dataclass(slots=True)
class Replica:
    """Describe one Wikimedia Wiki Replica database.

    Attributes:
        project: Project database name without the ``_p`` suffix.
        extension: Optional extension database. ``termstore`` is mainly
            used with ``wikidatawiki`` for Wikibase term data.

    Examples:
        >>> Replica("zhwiki").database
        'zhwiki_p'
        >>> Replica.wikidata_terms().database
        'wikidatawiki_p'

    """

    project: str
    extension: str | None = None
    _engine: Engine | None = field(
        default=None,
        init=False,
        repr=False,
        compare=False,
    )

    @property
    def hostname(self) -> str:
        """Analytics service hostname for this replica."""
        target = (
            self.project
            if self.extension is None
            else f"{self.extension}.{self.project}"
        )
        return f"{target}.analytics.db.svc.wikimedia.cloud"

    @property
    def database(self) -> str:
        """Physical replica database name."""
        return f"{self.project}_p"

    @property
    def url(self) -> URL:
        """SQLAlchemy URL for this replica."""
        return URL.create(
            "mysql+pymysql",
            host=self.hostname,
            database=self.database,
            query={
                "charset": "utf8mb4",
                "read_default_file": str(_CREDENTIALS_FILE),
            },
        )

    def query(
        self,
        statement: ReplicaStatement,
        *,
        parameters: Mapping[str, Any] | None = None,
        schema_overrides: Mapping[str, PolarsDataType] | None = None,
        purpose: SourcePurpose | None = None,
        scope: SourceScope | None = None,
    ) -> QueryFrame:
        """Create a deferred query frame.

        Args:
            statement: SQLAlchemy select expression to execute.
            parameters: Optional values for named bind parameters.
            schema_overrides: Optional Polars dtypes keyed by result
                column name.
            purpose: Public intent for this source read.
            scope: Public pages, project, categories or template.

        Returns:
            A frame that has not opened a database connection.

        """
        return QueryFrame(
            self,
            statement,
            parameters=parameters or {},
            schema_overrides=schema_overrides or {},
            purpose=purpose,
            scope=scope,
        )

    @property
    def engine(self) -> Engine:
        """Shared SQLAlchemy engine, created on first use."""
        if self._engine is not None:
            return self._engine
        self._engine = _create_engine(self)
        return self._engine

    @classmethod
    def from_site(
        cls,
        site: BaseSite,
        *,
        extension: str | None = None,
    ) -> Self:
        """Create replica configuration from a Pywikibot site.

        Args:
            site: Site whose database name identifies the project.
            extension: Optional extension database name.

        Returns:
            Replica configuration for the site's project.

        Examples:
            >>> from unittest.mock import Mock
            >>> site = Mock()
            >>> site.dbName.return_value = "zhwiki"
            >>> Replica.from_site(site).database
            'zhwiki_p'

        """
        return cls(site.dbName(), extension=extension)

    @classmethod
    def wikidata_terms(cls) -> Self:
        """Create configuration for Wikidata's termstore replica.

        Returns:
            Replica configuration for the Wikibase termstore database.

        """
        return cls(
            "wikidatawiki",
            extension="termstore",
        )


@dataclass(frozen=True, slots=True)
class QueryFrame:
    """Defer one replica select and return its typed Polars result.

    Attributes:
        replica: Wiki Replica on which to execute the statement.
        statement: SQLAlchemy select expression to execute.
        parameters: Values for named bind parameters.
        schema_overrides: Polars dtypes keyed by result column name.
        purpose: Public reason for the read, when supplied by its owner.
        scope: Public selection, without private bind values or SQL.

    """

    replica: Replica
    statement: ReplicaStatement
    parameters: Mapping[str, Any] = field(default_factory=dict)
    schema_overrides: Mapping[str, PolarsDataType] = field(
        default_factory=dict,
    )
    purpose: SourcePurpose | None = None
    scope: SourceScope | None = None

    def _report(self) -> None:
        """Record the read intent without logging SQL or credentials."""
        tables = sorted({
            node.name
            for node in iterate(self.statement)
            if isinstance(node, Table)
        })
        report_activity(
            "replica",
            "database_query",
            wiki=self.replica.project,
            target=", ".join(tables),
            references=[("table", table) for table in tables],
            purpose=self.purpose,
            scope=self.scope,
        )

    def collect(self) -> pl.DataFrame:
        """Execute the read-only query with the declared result schema.

        Returns:
            Eager query result ready for native Polars expressions.

        """
        self._report()
        names, rows = _fetch(
            self.replica,
            self.statement,
            self.parameters,
        )
        return pl.DataFrame(
            rows,
            schema=names,
            schema_overrides=dict(self.schema_overrides),
            orient="row",
        )

    def collect_timed(self) -> tuple[dt.datetime, pl.DataFrame]:
        """Timestamp the final successful fetch of a streamed result.

        Returns:
            UTC completion before projection and the full eager table.

        Raises:
            ValueError: The decoded result exceeds the worker budget.
        """
        self._report()
        batches = []
        size = 0
        with self.replica.engine.connect() as connection:
            result = connection.execution_options(
                stream_results=True,
            ).execute(self.statement, dict(self.parameters))
            names = tuple(result.keys())
            while True:
                rows = result.fetchmany(_FETCH_ROWS)
                finished = len(rows) < _FETCH_ROWS
                if finished:
                    observed_at = dt.datetime.now(dt.UTC)
                if rows or not batches:
                    batch = pl.DataFrame(
                        [tuple(row) for row in rows],
                        schema=names,
                        schema_overrides=dict(self.schema_overrides),
                        orient="row",
                    )
                    size += batch.estimated_size()
                    if size > _MAX_STREAM_BYTES:
                        message = "Replica stream exceeds its byte limit."
                        raise ValueError(message)
                    batches.append(batch)
                if finished:
                    break
        return observed_at, pl.concat(batches)


def _create_engine(replica: Replica) -> Engine:
    """Create a single-connection engine for a replica.

    Args:
        replica: Target database configuration.

    Returns:
        An engine that reuses one connection and recycles it every ten
        minutes.

    """
    return create_engine(
        replica.url,
        max_overflow=0,
        pool_recycle=_CONNECTION_RECYCLE_SECONDS,
        pool_size=1,
    )


def _fetch(
    replica: Replica,
    statement: ReplicaStatement,
    parameters: Mapping[str, Any],
) -> tuple[tuple[str, ...], list[tuple[Any, ...]]]:
    """Fetch a replica query while its connection is open.

    Args:
        replica: Target database configuration.
        statement: SQLAlchemy select expression to execute.
        parameters: Values for named bind parameters.

    Returns:
        Result-column names and materialized row tuples.

    """
    with replica.engine.connect() as connection:
        result = connection.execution_options(
            stream_results=True,
        ).execute(statement, dict(parameters))
        return tuple(result.keys()), [tuple(row) for row in result.fetchall()]
