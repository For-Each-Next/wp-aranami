"""Select the private source archive and its saved article scope."""

from __future__ import annotations

import re
from functools import cache
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy import URL, create_engine

from shared.config import PROJECT_DATA_SCOPES
from shared.support.files import atomic_json, read_json_object
lazy from data.project_base import project_members
lazy from data.project_revision_archive import ProjectRevisionArchive

if TYPE_CHECKING:
    from typing import Literal

    from sqlalchemy import Engine

CONFIG_PATH = Path("state/project-revision-database.json")
_MAX_CONFIG_BYTES = 1024
_TOOL_DATABASE = re.compile(r"[su][0-9]+__aranami_project_revisions")
_PROJECTS = {
    f"{language}wiki": project for language, project in PROJECT_DATA_SCOPES
}


def database_name(runtime: Path) -> str | None:
    """Read the private database name from runtime configuration.

    Returns:
        The configured database, or none before provisioning.

    Raises:
        ValueError: The configured database or file schema is invalid.
    """
    try:
        row = read_json_object(runtime / CONFIG_PATH, _MAX_CONFIG_BYTES)
    except FileNotFoundError:
        return None
    database = row.get("database")
    schema = row.get("schema")
    if (
        set(row) != {"schema", "database"}
        or type(schema) is not int
        or schema != 1
        or not isinstance(database, str)
        or _TOOL_DATABASE.fullmatch(database) is None
    ):
        message = "Invalid private project revision database configuration."
        raise ValueError(message)
    return database


@cache
def _engine(
    runtime: Path,
    database: str,
    *,
    migration: Literal["index", "compact"] | None = None,
) -> Engine:
    """Construct a lazy engine with existing tool credentials.

    Returns:
        The engine for this runtime's private database.
    """
    options: dict[str, int | str] = {"connect_timeout": 5, "read_timeout": 15}
    if migration == "index":
        # The index build needs its own connection pool and time budget.
        options.update(
            read_timeout=300,
            init_command="SET SESSION max_statement_time=240",
        )
    elif migration == "compact":
        options.update(
            connect_timeout=3,
            read_timeout=6,
            init_command=(
                "SET SESSION lock_wait_timeout=2, "
                "SESSION innodb_lock_wait_timeout=2"
            ),
        )
    return create_engine(
        URL.create(
            "mysql+pymysql",
            host="tools.db.svc.wikimedia.cloud",
            database=database,
            query={
                "charset": "utf8mb4",
                "read_default_file": str(runtime / ".my.cnf"),
            },
        ),
        connect_args=options,
        pool_pre_ping=True,
        pool_recycle=600,
        pool_size=1 if migration else 2,
        max_overflow=0,
    )


def migration_archives(
    runtime: Path, *, build_index: bool = False
) -> tuple[str, dict[str, ProjectRevisionArchive]]:
    """Bind the migration and its cursors to one selected catalog.

    Returns:
        The selection digest and private archives sharing its engine.

    Raises:
        ValueError: No private project database has been selected.
    """
    database = database_name(runtime)
    if database is None:
        message = "Revision migration requires a configured database."
        raise ValueError(message)
    engine = _engine(
        runtime.resolve(),
        database,
        migration="index" if build_index else "compact",
    )
    return sha256(database.encode()).hexdigest(), {
        wiki: ProjectRevisionArchive(
            engine,
            wiki,
            frame_directory=runtime / "data/project-revision-bodies",
        )
        for wiki in _PROJECTS
    }


def for_wiki(runtime: Path, wiki: str) -> ProjectRevisionArchive | None:
    """Select the configured archive without opening a connection.

    Returns:
        The wiki's archive, or none for an unconfigured runtime.
    """
    if wiki not in _PROJECTS or (database := database_name(runtime)) is None:
        return None
    return ProjectRevisionArchive(
        _engine(runtime.resolve(), database),
        wiki,
        frame_directory=runtime / "data/project-revision-bodies",
    )


def activate(runtime: Path, database: str) -> None:
    """Initialize the provisioned private database before selecting it.

    Raises:
        ValueError: The name is invalid or another database is in use.
    """
    selected = database_name(runtime)
    if _TOOL_DATABASE.fullmatch(database) is None or selected not in {
        None,
        database,
    }:
        message = "Use the provisioned private project revision database."
        raise ValueError(message)
    engine = _engine(runtime.resolve(), database)
    for wiki in _PROJECTS:
        ProjectRevisionArchive(
            engine,
            wiki,
            frame_directory=runtime / "data/project-revision-bodies",
        ).initialize()
    atomic_json(
        runtime / CONFIG_PATH,
        {"schema": 1, "database": database},
        max_bytes=_MAX_CONFIG_BYTES,
    )


def project_article_heads(members: pl.DataFrame) -> dict[int, int]:
    """Return the exact heads of project articles and their talk pages.

    Returns:
        An ordered page-to-revision mapping for existing scoped pages.
    """
    if "page_revision" in members.columns:
        subject, talk = "page_revision", "talk_revision"
    elif "rev_id" in members.columns:
        subject, talk = "rev_id", "talk_page_rev"
    else:
        subject, talk = "page_rev_latest", "talk_page_latest"
    articles = members.filter(
        (pl.col("page_namespace") == 0) & (pl.col("page_is_redirect") == 0),
    )
    heads = dict(
        pl
        .concat([
            articles.select("page_id", pl.col(subject).alias("revision")),
            articles.select(
                pl.col("talk_page_id").alias("page_id"),
                pl.col(talk).alias("revision"),
            ),
        ])
        .filter((pl.col("page_id") > 0) & (pl.col("revision") > 0))
        .rows(),
    )
    return dict(sorted(heads.items()))


def saved_scope(runtime: Path, wiki: str) -> frozenset[int]:
    """Read the latest saved project article and talk identities.

    Returns:
        Page IDs eligible for a full exact-revision acquisition.
    """
    current = project_members(wiki, _PROJECTS[wiki], runtime=runtime)
    if current is None:
        return frozenset()
    return frozenset(project_article_heads(current[1]))
