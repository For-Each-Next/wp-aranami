"""Attribute exact token sequences in successive public revisions.

The matcher keeps unchanged edges first, then follows the longest
available contiguous runs in the edited region. Moved tokens retain
their original identities and a copy cannot reuse a live token. An
exact revert restores the earlier sequence using reversible edits.
For partial restorations, prefer recent deleted runs over introducing
new tokens. Isolated short words and punctuation need context to
establish a restoration. Repeated phrases are inherently ambiguous.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from collections import defaultdict
from itertools import islice
from typing import TYPE_CHECKING

import regex

from data.articles.attribution_checkpoints import Edit

if TYPE_CHECKING:
    from collections.abc import Iterator

    from data.articles.attribution_checkpoints import (
        Checkpoint,
        Source,
        Splice,
    )

# Han ideographs stand alone. Keep other letter, number and combining
# mark runs together, and retain each punctuation and markup character.
_TOKEN = regex.compile(r"\p{Han}|[\p{L}\p{N}\p{M}--\p{Han}]+|\S", regex.V1)
_CANDIDATES = 16
_MIN_RESTORED_WORD = 4

type Locations = dict[str, list[tuple[list[int], int]]]


def _index(
    words: list[str], sequence: list[int], locations: Locations
) -> None:
    for offset, token in enumerate(sequence):
        candidates = locations[words[token]]
        if len(candidates) >= 2 * _CANDIDATES:
            del candidates[:-_CANDIDATES]
        candidates.append((sequence, offset))


def _match(
    words: list[str],
    requested: list[str],
    start: int,
    locations: Locations,
    excluded: set[int],
) -> list[int]:
    """Resolve one contiguous run, bounding work on repeated words.

    Returns:
        Longest available run, preferring the last occurrence on ties.
    """
    matches = locations.get(requested[start], ())
    best = []
    for sequence, offset in islice(reversed(matches), _CANDIDATES):
        size = 0
        while (
            offset + size < len(sequence)
            and start + size < len(requested)
            and (token := sequence[offset + size]) not in excluded
            and words[token] == requested[start + size]
        ):
            size += 1
        if size > len(best):
            best = sequence[offset : offset + size]
            if start + size == len(requested):
                break
    return best


def _undo(before: list[int], after: list[int], offset: int) -> list[Splice]:
    """Encode reverse splices around monotonically retained IDs.

    Returns:
        Replacement regions in the new sequence with their old spans.
    """
    positions = {token: i for i, token in enumerate(after)}
    undo = []
    previous = current = 0
    for i, token in enumerate(before):
        position = positions.get(token, -1)
        if position < current:
            continue
        if i > previous or position > current:
            undo.append((
                current + offset,
                position - current,
                before[previous:i],
            ))
        previous = i + 1
        current = position + 1
    if previous < len(before) or current < len(after):
        undo.append((
            current + offset,
            len(after) - current,
            before[previous:],
        ))
    return undo


def _edges(
    words: list[str], live: list[int], new: list[str]
) -> tuple[int, int]:
    """Measure disjoint unchanged edges of the previous sequence.

    Returns:
        Token counts in the shared prefix and suffix.
    """
    limit = min(len(live), len(new))
    left = right = 0
    while left < limit and words[live[left]] == new[left]:
        left += 1
    while right < limit - left and words[live[-1 - right]] == new[-1 - right]:
        right += 1
    return left, right


class Attribution:
    """Extend a checked history from verified public revision texts."""

    def __init__(self, state: Checkpoint) -> None:
        """Index earlier digests and deleted spans."""
        self.state = state
        self._versions: dict[str, int] = {}
        self._removed: Locations = defaultdict(list)
        for count, edit in enumerate(state.edits, start=1):
            self._record(count, edit)

    def _record(self, count: int, edit: Edit) -> None:
        if edit.digest is not None:
            self._versions[edit.digest] = count
        for _, _, removed in edit.undo:
            _index(self.state.words, removed, self._removed)

    def _assign(self, old: list[int], new: list[str]) -> list[int]:
        """Preserve existing identities before allocating new tokens.

        Returns:
            The ordered token IDs for the edited span.
        """
        words = self.state.words
        current: Locations = defaultdict(list)
        _index(words, old, current)
        used: set[int] = set()
        unavailable = None
        result = []
        while len(result) < len(new):
            start = len(result)
            matched = _match(words, new, start, current, used)
            if matched:
                used.update(matched)
                result.extend(matched)
                continue
            word = new[start]
            if word in self._removed:
                if unavailable is None:
                    unavailable = set(self.state.live)
                restored = _match(
                    words, new, start, self._removed, unavailable
                )
                if len(restored) > 1 or (
                    restored and len(word) >= _MIN_RESTORED_WORD
                ):
                    unavailable.update(restored)
                    result.extend(restored)
                    continue
            result.append(len(words))
            words.append(word)
        return result

    def advance(self, source: Source, text: str | None) -> None:
        """Commit one visible edit or an explicit gap in public text.

        Raises:
            ValueError: Source visibility and the supplied body differ.
        """
        if source[-1] != (text is not None):
            message = "Revision visibility and attribution body differ."
            raise ValueError(message)
        live = self.state.live
        words = self.state.words
        digest = None
        undo: list[Splice] = []
        if text is not None:
            digest = hashlib.sha256(text.encode()).hexdigest()
            if (count := self._versions.get(digest)) is not None:
                restored = self.state.sequence(count)
                undo = _undo(live, restored, 0)
                self.state.live = restored
            else:
                tokens = _TOKEN.findall(text)
                start, tail = _edges(words, live, tokens)
                end = len(live) - tail
                old = live[start:end]
                replacement = self._assign(
                    old, tokens[start : len(tokens) - tail]
                )
                undo = _undo(old, replacement, start)
                live[start:end] = replacement
        edit = Edit(source, digest, len(words), undo)
        self.state.edits.append(edit)
        self._record(len(self.state.edits), edit)


def tokens_at_head(state: Checkpoint) -> Iterator[tuple[int, str]]:
    """Resolve surviving token IDs against allocation boundaries.

    Yields:
        Original revision ID and exact token text in source order.
    """
    edits = state.edits
    limits = [edit.token_count for edit in edits]
    for token in state.live:
        yield (
            edits[bisect_right(limits, token)].source[0],
            state.words[token],
        )
