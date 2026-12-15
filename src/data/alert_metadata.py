"""Retain public revision facts for Chinese project activity.

A website writer supplies verified bodies under its normal lease. Exact
revision facts include empty parses and survive restarts. The next
complete pass drops inactive or hidden inputs and reuses only the
specific parser versions that produced its requested observations.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Literal

import polars as pl

from shared.config import REFRESH_SECONDS
from shared.support.cache import ParquetCache
from shared.support.files import file_identity

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Callable, Iterable
    from pathlib import Path
    from typing import Protocol

    class _Revision(Protocol):
        """Fields shared by public history and readable body records."""

        @property
        def page_id(self) -> int: ...

        @property
        def revision_id(self) -> int: ...

        @property
        def timestamp(self) -> dt.datetime: ...

        @property
        def parent_id(self) -> int | None: ...

    class _HistoryRow(_Revision, Protocol):
        """Verified access policy for an exact historical revision."""

        @property
        def text_visible(self) -> bool: ...

    class _Content(_Revision, Protocol):
        """A readable main slot paired with its current title."""

        @property
        def title(self) -> str: ...

        @property
        def text(self) -> str: ...

        @property
        def sha1(self) -> str: ...


Direction = Literal["to", "from", "with"]
DiscussionKind = Literal["discussion", "talk"]


@dataclass(frozen=True, slots=True)
class AlertEvidence:
    """An active tag or independently matched discussion observation."""

    kind: str
    direction: Direction | None = None
    targets: tuple[str, ...] = ()
    discussion_title: str | None = None
    section: str | None = None
    started_at: dt.datetime | None = None
    started_on: str | None = None
    nominator: str | None = None
    reason: str | None = None
    discussion_kind: DiscussionKind | None = None
    topic_id: str | None = None
    participant_count: int | None = None
    closed_at: dt.datetime | None = None
    result: str | None = None

    @property
    def identity(
        self,
    ) -> tuple[str, Direction | None, tuple[str, ...], str | None]:
        """Tag identity independent of mutable details."""
        return (
            self.kind,
            self.direction,
            tuple(sorted(self.targets)),
            self.topic_id or self.section,
        )


@dataclass(frozen=True, slots=True)
class DeletionDiscussion:
    """Carry a matched section and its observed response evidence.

    Counts are known when a signed opening identifies the nominator.
    The opening and the nominator's follow-ups never count as replies.
    """

    discussion_url: str
    source_url: str
    source_revision_id: int
    started_at: str | None = None
    nominator: str | None = None
    participant_count: int | None = None
    delete_count: int | None = None
    keep_count: int | None = None
    result: str | None = None
    closed_at: str | None = None
    relisted: bool = False


@dataclass(frozen=True, slots=True)
class TagRevision:
    """Public history fields needed to verify a tag addition."""

    page_id: int
    revision_id: int
    parent_id: int | None
    timestamp: dt.datetime
    size: int | None
    text_visible: bool
    author: str | None


_LOG = logging.getLogger(__name__)
_RECONCILE_SECONDS = 6 * 3600
_RECONCILE_SLOTS = _RECONCILE_SECONDS // REFRESH_SECONDS
_STAMP = pl.Datetime("us", "UTC")
_EVIDENCE = pl.Struct({
    "subject": pl.String,
    "kind": pl.String,
    "direction": pl.String,
    "targets": pl.List(pl.String),
    "discussion_title": pl.String,
    "section": pl.String,
    "started_at": _STAMP,
    "started_on": pl.String,
    "nominator": pl.String,
    "reason": pl.String,
    "discussion_kind": pl.String,
    "topic_id": pl.String,
    "participant_count": pl.Int64,
    "closed_at": _STAMP,
    "result": pl.String,
})
_DISCUSSION = pl.Struct({
    "subject": pl.String,
    "discussion_url": pl.String,
    "source_url": pl.String,
    "source_revision_id": pl.Int64,
    "started_at": pl.String,
    "nominator": pl.String,
    "participant_count": pl.Int64,
    "delete_count": pl.Int64,
    "keep_count": pl.Int64,
    "result": pl.String,
    "closed_at": pl.String,
    "relisted": pl.Boolean,
})
_HISTORY = pl.Struct({
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "parent_id": pl.Int64,
    "timestamp": _STAMP,
    "size": pl.Int64,
    "text_visible": pl.Boolean,
    "author": pl.String,
})
_SCHEMA = {
    "wiki": pl.String,
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "parser": pl.String,
    "source": pl.String,
    "content_hash": pl.String,
    "evidence": pl.List(_EVIDENCE),
    "discussions": pl.List(_DISCUSSION),
    "titles": pl.List(pl.String),
    "history": pl.List(_HISTORY),
    "digest": pl.String,
}
_TABLE = ParquetCache(
    schema=_SCHEMA,
    contract="project-alert-metadata:3",
    observe=False,
    max_rows=10_000,
    max_bytes=16 * 1024 * 1024,
)
type _Key = tuple[str, int, int, str, str]
type AlertRows = dict[str, tuple[AlertEvidence, ...]]


def _digest(value: object) -> str:
    """Return a stable digest of source dependencies or stored facts."""
    raw = json.dumps(
        value,
        default=str,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def tag_parser(kind: str) -> str:
    """Identify the versioned parser of a direct maintenance tag.

    Returns:
        The same contract for historical and current tag reads.
    """
    return f"tag:1:{kind}"


class AlertMetadata:
    """Reuse verified observations for active sources."""

    def __init__(
        self,
        wiki: str,
        path: Path | None,
        *,
        observed_at: dt.datetime | None = None,
    ) -> None:
        """Validate previously saved revision facts."""
        self._wiki = wiki
        self._path = path
        self._rows: dict[_Key, dict] = {}
        self._active: set[_Key] = set()
        self._dirty = False
        self._observed_at = observed_at
        self._epoch: tuple | None = None
        if path is None:
            return
        marker = file_identity(
            path.parent.parent / "revisions/restricted-epoch"
        )
        self._epoch = marker[1:] if marker else None
        try:
            saved = _TABLE.read_required(path)
        except FileNotFoundError:
            return
        except ValueError:
            _LOG.warning("Rebuilding invalid alert metadata at %s.", path)
            self._dirty = True
            return
        for row in saved.iter_rows(named=True):
            digest = row.pop("digest")
            if row["wiki"] != wiki or _digest(row) != digest:
                self._dirty = True
                continue
            key = (
                row["wiki"],
                row["page_id"],
                row["revision_id"],
                row["parser"],
                row["source"],
            )
            self._rows[key] = {**row, "digest": digest}

    def _key(
        self,
        revision: _Revision,
        title: str,
        parser: str,
    ) -> _Key:
        """Return a source key valid only for the selected owner."""
        return (
            self._wiki,
            revision.page_id,
            revision.revision_id,
            parser,
            _digest((title, revision.timestamp, revision.parent_id)),
        )

    def saved_tags(
        self,
        revision: _HistoryRow,
        title: str,
        kind: str,
    ) -> tuple[AlertEvidence, ...] | None:
        """Read tag evidence under fresh Replica visibility.

        Returns:
            Parsed tags, including empty results, or none if this
            visible history row still needs its original body.
        """
        if not revision.text_visible:
            return None
        key = self._key(revision, title, tag_parser(kind))
        row = self._rows.get(key)
        if row is None or row["evidence"] is None:
            return None
        self._active.add(key)
        return self._decode(row["evidence"]).get(title, ())

    def observation(self, revision: _Content, parser: str) -> str:
        """Identify a time-bounded check of mutable surrounding data.

        Returns:
            A dependency that rotates every six hours, staggered by
            page ID. A known restriction expires all selections early.
        """
        if self._observed_at is None:
            return parser
        stamp = int(self._observed_at.timestamp())
        offset = revision.page_id % _RECONCILE_SLOTS * REFRESH_SECONDS
        period = (stamp + offset) // _RECONCILE_SECONDS
        return f"{parser}:{period}:{self._epoch}"

    def _saved(
        self, revision: _Content, parser: str, field: str
    ) -> list | None:
        """Return facts for the exact verified body, if available."""
        key = self._key(revision, revision.title, parser)
        row = self._rows.get(key)
        if row is None or row[field] is None:
            return None
        content_hash = (
            revision.sha1 or hashlib.sha256(revision.text.encode()).hexdigest()
        )
        if row["content_hash"] != content_hash:
            return None
        self._active.add(key)
        return row[field]

    def _read(
        self,
        revision: _Content,
        parser: str,
        field: str,
        build: Callable[[], list],
    ) -> list:
        """Select one parser's result for this visible revision.

        Returns:
            Existing or newly calculated records, including empty lists.
        """
        if (saved := self._saved(revision, parser, field)) is not None:
            return saved
        key = self._key(revision, revision.title, parser)
        content_hash = (
            revision.sha1 or hashlib.sha256(revision.text.encode()).hexdigest()
        )
        records = build()
        row = {
            "wiki": self._wiki,
            "page_id": revision.page_id,
            "revision_id": revision.revision_id,
            "parser": parser,
            "source": key[-1],
            "content_hash": content_hash,
            "evidence": None,
            "discussions": None,
            "titles": None,
            "history": None,
            field: records,
        }
        row["digest"] = _digest(row)
        self._rows[key] = row
        self._dirty = True
        self._active.add(key)
        return records

    def saved_history(
        self, revision: _Content, parser: str
    ) -> list[TagRevision] | None:
        """Return a checked selection, including a known empty range."""
        rows = self._saved(revision, parser, "history")
        return (
            [TagRevision(**row) for row in rows] if rows is not None else None
        )

    def retain_history(
        self, revision: _Content, parser: str, rows: list[TagRevision]
    ) -> None:
        """Remember a selection without retaining edit summaries."""
        self._read(
            revision, parser, "history", lambda: [asdict(row) for row in rows]
        )

    def saved_titles(
        self, revision: _Content, parser: str
    ) -> tuple[str, ...] | None:
        """Return the associated titles, including empty results."""
        rows = self._saved(revision, parser, "titles")
        return tuple(rows) if rows is not None else None

    def evidence(
        self,
        revision: _Content,
        parser: str,
        build: Callable[[], AlertRows],
    ) -> AlertRows:
        """Return revision-local evidence keyed by canonical subject."""

        def parse() -> list[dict]:
            """Return flattened facts in source order."""
            return [
                {"subject": subject, **asdict(item)}
                for subject, items in build().items()
                for item in items
            ]

        return self._decode(self._read(revision, parser, "evidence", parse))

    @staticmethod
    def _decode(records: list[dict]) -> AlertRows:
        """Return ordered tag and discussion evidence by subject."""
        entries = defaultdict(list)
        for record in records:
            fields = record.copy()
            subject = fields.pop("subject")
            fields["targets"] = tuple(fields["targets"])
            entries[subject].append(AlertEvidence(**fields))
        return {name: tuple(rows) for name, rows in entries.items()}

    def discussions(
        self,
        revision: _Content,
        build: Callable[[], Iterable[tuple[str, DeletionDiscussion]]],
    ) -> Iterable[tuple[str, DeletionDiscussion]]:
        """Yield the log's public cases in source order."""

        def parse() -> list[dict]:
            """Return flattened cases including closure evidence."""
            return [
                {"subject": name, **asdict(item)} for name, item in build()
            ]

        for record in self._read(revision, "deletion:2", "discussions", parse):
            fields = record.copy()
            subject = fields.pop("subject")
            yield subject, DeletionDiscussion(**fields)

    def titles(
        self,
        revision: _Content,
        parser: str,
        build: Callable[[], Iterable[str]],
    ) -> tuple[str, ...]:
        """Return linked titles from a verified revision."""
        return tuple(
            self._read(revision, parser, "titles", lambda: list(build()))
        )

    def save(self) -> None:
        """Commit only facts used by this successful observation."""
        if self._path is not None and (
            self._dirty or self._rows.keys() != self._active
        ):
            frame = pl.DataFrame(
                [self._rows[key] for key in sorted(self._active)],
                schema=_SCHEMA,
            )
            _TABLE.write(self._path, frame)
