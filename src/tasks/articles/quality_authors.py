"""Rotate public contributor observations through each base read."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import polars as pl

from data.articles import quality_authors
from shared.sources.quarry.users import MAX_ACTIVITY_NAMES
lazy from data.articles import current_quality, enwiki_directory

if TYPE_CHECKING:
    from pathlib import Path

    from shared.project_base import ProjectBase

_LOGGER = logging.getLogger(__name__)
_LOAD_ERRORS = (OSError, ValueError, pl.exceptions.PolarsError)
_PROJECTS = {"zhwiki", "enwiki"}


def _prior_activity(runtime: Path, wiki: str) -> pl.DataFrame:
    """Read the rotation order, restarting after invalid observations.

    Returns:
        Valid prior observations or an empty rotation for recovery.
    """
    try:
        if wiki == "zhwiki":
            return quality_authors.load_activity(
                runtime / quality_authors.ACTIVITY_PATH
            )
        return enwiki_directory.read_author_activity(runtime)
    except ValueError:
        _LOGGER.warning("Invalid contributor activity for %s.", wiki)
        return pl.DataFrame(schema=quality_authors.ACTIVITY_SCHEMA)


def activity_names(runtime: Path, wiki: str) -> tuple[str, ...]:
    """Select previously credited accounts for the next base statement.

    Returns:
        Unchecked then least recently checked public accounts. A missing
        optional directory leaves the core project capture available.
    """
    if wiki not in _PROJECTS:
        return ()
    try:
        names = (
            current_quality.author_activity_names(runtime)
            if wiki == "zhwiki"
            else enwiki_directory.author_activity_names(runtime)
        )
        checked = _prior_activity(runtime, wiki)
        return tuple(
            names
            .filter(quality_authors.valid_account_name())
            .join(
                checked.select("name", "observed_at"),
                on="name",
                how="left",
                validate="1:1",
            )
            .sort("observed_at", "name", nulls_last=False)
            .head(MAX_ACTIVITY_NAMES)["name"]
        )
    except _LOAD_ERRORS:
        _LOGGER.warning(
            "Contributor selection unavailable for %s.", wiki, exc_info=True
        )
        return ()


def record_activity(runtime: Path, wiki: str, base: ProjectBase) -> None:
    """Retain public edits with the same observation time as membership.

    The base contains one row per requested account, including explicit
    unknowns. Repeated delivery preserves the original observation.
    """
    if wiki not in _PROJECTS or base.activity.is_empty():
        return
    try:
        rows = base.activity.with_columns(
            pl.lit(base.observed_at).alias("observed_at")
        ).cast(pl.Schema(quality_authors.ACTIVITY_SCHEMA))
        if wiki == "zhwiki":
            quality_authors.save_activity(
                runtime / quality_authors.ACTIVITY_PATH, rows
            )
        else:
            enwiki_directory.checkpoint_author_activity(runtime, rows)
    except _LOAD_ERRORS:
        _LOGGER.warning(
            "Contributor activity unavailable for %s.", wiki, exc_info=True
        )
