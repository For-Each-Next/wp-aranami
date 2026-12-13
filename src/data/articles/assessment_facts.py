"""Retain project grades independently of talk histories.

Each row describes one public talk revision, its exact parser context
and the result of literal banner extraction. A proof about consecutive
revisions belongs to the history stores. A parser result survives
changes to a proof boundary, article title or selected grade.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import defaultdict
from typing import TYPE_CHECKING, Self

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from data.revisions import RevisionStore
from shared.support.cache import ParquetCache
from shared.support.files import (
    encode_json,
    exclusive_file_lock,
    file_identity,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from types import TracebackType

_LOG = logging.getLogger(__name__)
_KEYS = ["talk_page_id", "revision_id"]
_SCHEMA = {
    "talk_page_id": pl.Int64,
    "revision_id": pl.Int64,
    "parser": pl.String,
    "grade": pl.String,
    "digest": pl.Binary,
}
_SHARD_SIZE = 100_000
_MAX_GRADE = 128
_TABLE = ParquetCache(
    schema=_SCHEMA,
    contract="video-games-project-banner:1",
    max_rows=250_000,
    max_bytes=32 * 1024 * 1024,
    reuse=True,
)
type _Value = tuple[str, str | None, bytes]
type _Changes = dict[tuple[int, int], _Value | None]


def _scope(wiki: str) -> str:
    """Return the bounded identity of one project's banner source.

    Raises:
        ValueError: The database has no configured banner parser.
    """
    if wiki not in {"zhwiki", "enwiki"}:
        message = "Unknown project assessment source."
        raise ValueError(message)
    return f"{wiki}-video-games-banner"


def _path(runtime: Path, wiki: str, shard: int) -> Path:
    """Return the revision facts for a bounded range of talk IDs."""
    return storage_path(
        runtime,
        str(DEFAULT_ROOT / f"{_scope(wiki)}--{shard}.parquet"),
    )


def _lock(runtime: Path, wiki: str) -> Path:
    """Return the shared writer lock for both chart and proof scans."""
    path = storage_path(runtime, f"state/{_scope(wiki)}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _read(path: Path) -> pl.DataFrame:
    """Read one strictly validated shard, rebuilding broken facts.

    Returns:
        The typed table or empty input for independent re-extraction.
    """
    try:
        return _TABLE.read_required(path)
    except FileNotFoundError:
        pass
    except ValueError:
        _LOG.warning("Rebuilding damaged assessment facts in %s.", path)
    return pl.DataFrame(schema=_SCHEMA)


def _merge(path: Path, changes: _Changes) -> None:
    """Merge checked results with the latest writer's table."""
    previous = _read(path)
    replaced = pl.DataFrame(
        list(changes),
        schema={name: _SCHEMA[name] for name in _KEYS},
        orient="row",
    )
    rows = [
        (*key, *fields)
        for key, fields in changes.items()
        if fields is not None
    ]
    current = pl.concat([
        previous.join(replaced, on=_KEYS, how="anti"),
        pl.DataFrame(rows, schema=_SCHEMA, orient="row"),
    ]).sort(_KEYS)
    if not previous.equals(current):
        _TABLE.write(path, current)


def invalidate(
    runtime: Path,
    wiki: str,
    talk_page_ids: Iterable[int],
    *,
    revision_ids: Iterable[int] | None = None,
) -> None:
    """Withdraw facts for missing, restricted or transferred revisions.

    Args:
        runtime: Durable data home.
        wiki: Source database.
        talk_page_ids: Previous owners requiring a visibility update.
        revision_ids: Affected revisions, or all on the selected talks.
    """
    pages = set(talk_page_ids)
    if not pages:
        return
    affected = pl.col("talk_page_id").is_in(pages)
    if revision_ids is not None:
        affected &= pl.col("revision_id").is_in(set(revision_ids))
    with exclusive_file_lock(_lock(runtime, wiki)):
        for shard in {page // _SHARD_SIZE for page in pages}:
            path = _path(runtime, wiki, shard)
            rows = _read(path)
            public = rows.filter(~affected)
            if public.height != rows.height:
                _TABLE.write(path, public)


class BannerFacts:
    """Reuse exact visible talk grades within a bounded collector pass.

    The parser identity covers the wiki, project, assessment profile,
    banner rules and their source aliases. A per-row checksum binds the
    result, input text and revision identity. Unknown and blank grades
    remain distinct. Only updates need the writer lock.
    """

    def __init__(self, runtime: Path, wiki: str, parser: str) -> None:
        """Select a scoped parser and remember inventory availability.

        Raises:
            ValueError: The parser identifier is invalid.
        """
        if not re.fullmatch(r"[0-9a-f]{64}", parser):
            message = "Banner facts require a parser SHA-256."
            raise ValueError(message)
        self.runtime = runtime
        self.wiki = wiki
        self.parser = parser
        self._saved: dict[int, dict[int, _Value]] = {}
        self._changes: dict[int, _Changes] = defaultdict(dict)
        self._inventory = RevisionStore.for_wiki(
            runtime,
            wiki,
        ).talk_visibility_path()
        self._epoch = runtime / "data/revisions/restricted-epoch"
        self._version = self._visibility()

    def _visibility(self) -> tuple:
        """Return the inventory and restriction generations."""
        return file_identity(self._inventory), file_identity(self._epoch)

    def __enter__(self) -> Self:
        """Return the working set for this collection pass."""
        return self

    def __exit__(
        self,
        _kind: type[BaseException] | None,
        _exception: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        """Checkpoint facts if visibility is unchanged."""
        if not self._changes:
            return
        with exclusive_file_lock(_lock(self.runtime, self.wiki)):
            if self._visibility() != self._version:
                return
            for shard, updates in self._changes.items():
                _merge(_path(self.runtime, self.wiki, shard), updates)

    def _talk(self, talk_page_id: int) -> dict[int, _Value]:
        """Return the selected talk's facts for this pass."""
        if talk_page_id not in self._saved:
            path = _path(self.runtime, self.wiki, talk_page_id // _SHARD_SIZE)
            selected = _read(path).filter(
                pl.col("talk_page_id") == talk_page_id,
            )
            self._saved[talk_page_id] = {
                revision: (parser, grade, digest)
                for _, revision, parser, grade, digest in selected.iter_rows()
            }
        return self._saved[talk_page_id]

    def grade(
        self,
        talk_page_id: int,
        revision_id: int,
        text: str | None,
        parse: Callable[[str], str | None],
    ) -> str | None:
        """Extract a literal grade at most once per valid source.

        Args:
            talk_page_id: Verified owner of the exact revision.
            revision_id: Public revision selected by the history.
            text: Verified content, or none for an unavailable source.
            parse: Project parser for a visible body.

        Returns:
            The retained grade, or none for unsupported evidence.

        Raises:
            ValueError: A revision identity or class label is invalid.
        """
        key = talk_page_id, revision_id
        if any(type(value) is not int or value <= 0 for value in key):
            message = "Banner facts require positive revision identities."
            raise ValueError(message)
        saved = self._talk(talk_page_id)
        shard = talk_page_id // _SHARD_SIZE
        if text is None:
            if saved.pop(revision_id, None) is not None:
                self._changes[shard][key] = None
            return None
        source = hashlib.sha256(text.encode()).hexdigest()

        def checksum(grade: str | None) -> bytes:
            """Bind the literal result to its source.

            Returns:
                The checksum of the exact revision facts.
            """
            return hashlib.sha256(
                encode_json({
                    "scope": _scope(self.wiki),
                    "revision": key,
                    "source": source,
                    "parser": self.parser,
                    "grade": grade,
                }),
            ).digest()

        previous = saved.get(revision_id)
        if previous is not None:
            parser, grade, digest = previous
            if parser == self.parser and digest == checksum(grade):
                return grade
        grade = parse(text)
        if grade is not None and (
            not isinstance(grade, str)
            or len(grade) > _MAX_GRADE
            or not grade.isprintable()
        ):
            message = "Invalid project banner grade."
            raise ValueError(message)
        result = self.parser, grade, checksum(grade)
        self._changes[shard][key] = saved[revision_id] = result
        return grade
