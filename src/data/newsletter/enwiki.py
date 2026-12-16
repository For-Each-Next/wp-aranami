"""Read the independently published English newsletter translations."""

from __future__ import annotations

import datetime as dt
import re
from functools import lru_cache
from typing import TYPE_CHECKING, Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    field_validator,
)

from shared.support.files import file_identity, read_regular

if TYPE_CHECKING:
    from pathlib import Path

ARCHIVE_PATH = "data/newsletter-enwiki.json"
_MAX_BYTES = 8 * 1024 * 1024


def _destination(url: str) -> str:
    """Check a link without changing the original destination.

    Returns:
        The exact HTTP or HTTPS URL, including the original fragment.

    Raises:
        ValueError: The URL is unsafe or incomplete.
    """
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or re.search(r"[\x00-\x20\\]", url)
    ):
        msg = "Invalid newsletter link."
        raise ValueError(msg)
    return url


type Text = Annotated[str, Field(min_length=1)]
type Link = tuple[Text, Annotated[str, AfterValidator(_destination)]]
type Line = Annotated[tuple[Text | Link, ...], Field(min_length=1)]


class _Record(BaseModel):
    """Require the published schema and immutable records."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class Block(_Record):
    """Group related lines such as list items or table cells."""

    kind: Literal[
        "p", "h3", "h4", "question", "quote", "pre", "ul", "ol", "row"
    ]
    lines: tuple[Line, ...] = Field(min_length=1)


class Section(_Record):
    """Keep a local fragment and its English source together."""

    anchor: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    source: str = Field(
        pattern=r"^(/[A-Za-z0-9_]+|#:~:text=[A-Za-z0-9%_.-]+)?$"
    )
    revision: PositiveInt
    title: Line
    blocks: tuple[Block, ...] = Field(min_length=1)


class Edition(_Record):
    """Store a dated issue, including indexed drafts."""

    date: str = Field(pattern=r"^[0-9]{8}$")
    revision: PositiveInt
    status: Literal["published", "draft", "unreleased"]
    sections: tuple[Section, ...] = Field(min_length=1)

    @field_validator("sections")
    @classmethod
    def distinct_anchors(
        cls, sections: tuple[Section, ...]
    ) -> tuple[Section, ...]:
        """Reject duplicate or reserved fragment destinations.

        Returns:
            The issue's sections in reading order.

        Raises:
            ValueError: A link would be ambiguous.
        """
        anchors = {section.anchor for section in sections}
        if len(anchors) != len(sections) or anchors & {"page-top", "main"}:
            msg = "Ambiguous newsletter fragment."
            raise ValueError(msg)
        return sections


class Archive(_Record):
    """Describe the reviewed upload and its exact English index."""

    version: Literal[1]
    index_revision: PositiveInt
    model: Text
    issues: tuple[Edition, ...] = Field(min_length=1)

    @field_validator("issues")
    @classmethod
    def chronological(cls, issues: tuple[Edition, ...]) -> tuple[Edition, ...]:
        """Check the archive's public issue keys.

        Returns:
            Valid issues in publication order.

        Raises:
            ValueError: A date is invalid, repeated or out of sequence.
        """
        dates = [dt.date.fromisoformat(issue.date) for issue in issues]
        if dates != sorted(set(dates)):
            msg = "Expected unique dates in chronological order."
            raise ValueError(msg)
        return issues


@lru_cache(maxsize=1)
def _load(path: Path, _identity: tuple[int, ...]) -> Archive:
    """Validate one complete generation on a cache miss.

    Returns:
        An immutable translation archive.
    """
    return Archive.model_validate_json(read_regular(path, _MAX_BYTES))


def read_archive(runtime: Path) -> Archive:
    """Reuse the validated archive until the selected file changes.

    Returns:
        The complete English newsletter archive.

    Raises:
        OSError: The archive is missing or its path is unsafe.
    """
    path = runtime / ARCHIVE_PATH
    identity = file_identity(path)
    if identity is None or path.parent.is_symlink():
        msg = "No newsletter archive available."
        raise OSError(msg)
    return _load(path, identity)
