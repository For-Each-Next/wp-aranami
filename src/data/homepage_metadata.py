"""Retain visible Chinese homepage and newsletter revision facts.

Each writer selects public sources before lookup. After preparing every
active report it commits only the measurements still in use. Resolution,
membership, assessments and display windows are applied separately.
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING

import polars as pl

from data.paths import artifact_path
from shared.support.cache import ParquetCache

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

type Release = tuple[bool | None, int | None]
type _Key = tuple[str | int, int]

_LOG = logging.getLogger(__name__)
REGISTER_SCHEMA = {"date": pl.Date, "titles": pl.List(pl.String)}
_REGISTERS = ParquetCache(
    schema={
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "entries": pl.List(pl.Struct(REGISTER_SCHEMA)),
        "digest": pl.String,
    },
    contract="zhwiki:newsletter:registers:schema-1:vgc-1",
    max_rows=100,
    max_bytes=16 * 1024 * 1024,
)
_RELEASES = ParquetCache(
    schema={
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "game": pl.Boolean,
        "year": pl.Int32,
        "digest": pl.String,
    },
    contract="zhwiki:newsletter:game-releases:schema-1:category-infobox-1",
    max_rows=50_000,
    max_bytes=8 * 1024 * 1024,
)
_SUBJECTS = ParquetCache(
    schema={
        "source": pl.String,
        "revision_id": pl.Int64,
        "subjects": pl.List(pl.String),
        "digest": pl.String,
    },
    contract="zhwiki:homepage:schema-1:calendar-1:bulletins-1:queue-1",
    max_rows=50_000,
    max_bytes=16 * 1024 * 1024,
)
_ARCHIVES = ParquetCache(
    schema={
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "subject": pl.String,
        "digest": pl.String,
    },
    contract="zhwiki:homepage:archive-progress:schema-1:direct-subject-1",
    max_rows=100_000,
    max_bytes=32 * 1024 * 1024,
)


def _revision_key(page: int | None, revision: int | None) -> tuple[int, int]:
    """Validate exact numeric source identities.

    Returns:
        Positive page and revision IDs for a visible source.

    Raises:
        ValueError: Either supplied ID is not a positive integer.
    """
    if (
        type(page) is not int
        or type(revision) is not int
        or page <= 0
        or revision <= 0
    ):
        message = "Revision metadata requires exact page and revision IDs."
        raise ValueError(message)
    return page, revision


def _digest(key: _Key, text: str, value: tuple) -> str:
    """Bind the stored measurement to its verified input.

    Returns:
        Digest of the source identity, nullable outputs and input.
    """
    digest = hashlib.sha256(str((key, value)).encode())
    digest.update(text.encode())
    return digest.hexdigest()


class _ParsedRevisions:
    """Reconcile one typed metadata table under its writer lease."""

    def __init__(self, path: Path, table: ParquetCache) -> None:
        """Open the previous generation once per pass."""
        self.path = path
        self._table = table
        self._saved: dict[_Key, tuple[tuple, str]] = {}
        self._active: dict[_Key, tuple[tuple, str]] = {}
        try:
            rows = table.read_required(path)
        except FileNotFoundError:
            return
        except ValueError:
            _LOG.warning("Rebuilding incompatible revision facts at %s.", path)
            return
        self._saved = {
            (owner, revision): (tuple(fields), digest)
            for owner, revision, *fields, digest in rows.iter_rows()
        }

    def _lookup(self, key: _Key, text: str) -> tuple | None:
        """Verify the exact input identity and payload digest.

        Returns:
            Reusable fields, or none on a miss.
        """
        known = self._active.get(key) or self._saved.get(key)
        if known is None or _digest(key, text, known[0]) != known[1]:
            return None
        self._active[key] = known
        return known[0]

    def _select(
        self,
        key: _Key,
        text: str,
        build: Callable[[], tuple],
    ) -> tuple:
        """Reuse a compatible observation or rebuild this revision.

        Returns:
            Saved fields after checking the source and payload digest.
        """
        value = self._lookup(key, text)
        if value is None:
            value = build()
            self._active[key] = value, _digest(key, text, value)
        return value

    def commit(self) -> None:
        """Publish the changed active set after a successful pass."""
        if self._active == self._saved:
            return
        rows = [
            (*key, *value, digest)
            for key, (value, digest) in sorted(self._active.items())
        ]
        self._table.write(
            self.path,
            pl.DataFrame(rows, schema=self._table.schema, orient="row"),
        )
        self._saved = self._active.copy()


class ArchiveProgress(_ParsedRevisions):
    """Resume a cold archive under the dated inventory's writer lock."""

    def __init__(self, path: Path) -> None:
        """Keep incomplete subjects separate from committed coverage."""
        super().__init__(
            path.with_name("zhwiki-homepage-archive-progress.parquet"),
            _ARCHIVES,
        )

    def lookup(self, row: dict) -> str | None:
        """Select a direct subject by its currently visible head.

        Returns:
            Prior raw title, empty for blank text, or none on a miss.
        """
        if not row["text_visible"]:
            return None
        key = row["page_id"], row["revision_id"]
        known = self._lookup(key, row["title"])
        return known[0] if known else None

    def record(self, row: dict, subject: str) -> None:
        """Retain an immutable direct assignment without redirects."""
        key = row["page_id"], row["revision_id"]
        self._active[key] = (subject,), _digest(key, row["title"], (subject,))

    def finish(self) -> None:
        """Retire the checkpoint after publishing complete coverage."""
        self.path.unlink(missing_ok=True)


class GameReleases(_ParsedRevisions):
    """Keep nullable game and release observations for active issues."""

    def __init__(self, directory: Path) -> None:
        """Locate the table beside the newsletter observations."""
        super().__init__(
            artifact_path(directory, "zhwiki-game-releases.parquet"), _RELEASES
        )

    def measure(
        self,
        page: int | None,
        revision: int | None,
        text: str,
        parse: Callable[[str], Release],
    ) -> Release:
        """Measure a visible source with its exact saved identity.

        Returns:
            Game status and earliest supported year, including nulls.
        """
        key = _revision_key(page, revision)
        return self._select(key, text, lambda: parse(text))


class HomepageSubjects(_ParsedRevisions):
    """Retain raw subjects by exact revision and source title."""

    def __init__(self, path: Path) -> None:
        """Select the Chinese homepage parser contract."""
        super().__init__(path, _SUBJECTS)

    def titles(
        self,
        source: str,
        revision: int,
        text: str,
        parse: Callable[[str], list[str]],
    ) -> list[str]:
        """Return the ordered subjects before redirect resolution."""
        (subjects,) = self._select(
            (source, revision), text, lambda: (parse(text),)
        )
        return subjects.copy()


class RegisterEntries(_ParsedRevisions):
    """Store the complete register before applying reporting periods."""

    def __init__(self, directory: Path) -> None:
        """Locate the register alongside newsletter observations."""
        super().__init__(
            artifact_path(directory, "zhwiki-registers.parquet"), _REGISTERS
        )

    def measure(
        self,
        page: int | None,
        revision: int | None,
        text: str,
        parse: Callable[[str], list[dict]],
    ) -> pl.DataFrame:
        """Select an exact register before grade and redirect joins.

        Returns:
            All dated rows including explicit zeroes and unknowns.
        """
        key = _revision_key(page, revision)
        (entries,) = self._select(key, text, lambda: (parse(text),))
        return pl.DataFrame(entries, schema=REGISTER_SCHEMA)


class NewsletterMetadata:
    """Keep measurements for the active newsletter issues."""

    def __init__(self, directory: Path) -> None:
        """Open one scoped set of measurements for a scheduled pass."""
        self.games = GameReleases(directory)
        self.registers = RegisterEntries(directory)

    def commit(self) -> None:
        """Publish measurements after validating the issue set."""
        self.games.commit()
        self.registers.commit()
