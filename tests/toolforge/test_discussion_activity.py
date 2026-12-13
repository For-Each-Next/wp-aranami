"""Verify discussion activity labels from saved times and counts."""

# Exact durations and observed counts define the activity thresholds.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import re
from html import unescape
from unittest import TestCase

from webservice.pages import (
    _Page,  # ruff: ignore[import-private-name] - Verify independent activity states.
    _render,  # ruff: ignore[import-private-name] - Render unfiltered card fixtures.
)
from webservice.presentation import Interface

_NOW = dt.datetime(2026, 11, 9, 12, tzinfo=dt.UTC)


def _stamp(*, days: int = 0, hours: int = 0, seconds: int = 0) -> str:
    """Build an observed UTC time relative to the rendering clock.

    Returns:
        An exact source timestamp in seconds.
    """
    return (
        _NOW - dt.timedelta(days=days, hours=hours, seconds=seconds)
    ).isoformat(
        timespec="seconds",
    )


def _chip(
    *,
    started: str | None,
    latest: str | None,
    participants: int | None,
    comments: int | None,
    locale: str = "en",
) -> tuple[str, str]:
    """Render a detached discussion and read its visible activity text.

    Returns:
        The activity state and its optional label.
    """
    row = {
        "title": "Topic",
        "url": "https://zh.wikipedia.org/wiki/Talk:Game#Topic",
        "review_type": "discussion",
        "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Topic",
        "source_title": "Talk:Game",
        "subject_title": "Game",
        "subject_url": "https://zh.wikipedia.org/wiki/Game",
        "started_at": started,
        "replied_at": latest,
        "participant_count": participants,
        "comment_count": comments,
        "extract": "Complete opening comment.",
    }
    section = _Page(locale).reviews(
        {"reviews": {"items": [], "discussions": [row]}},
        _NOW,
        discussion=True,
    )
    output = _render("includes/article_cards.html", {"section": section})
    chip = re.search(
        r'<div class="cdx-info-chip cdx-info-chip--(?:progressive|notice)" '
        r'data-discussion-activity="([^"]+)">\s*'
        r'<span class="cdx-info-chip__text">([^<]+)</span>',
        output,
    )
    if chip is None:
        assert "data-discussion-activity" not in output
        return "ordinary", ""
    return chip[1], unescape(chip[2])


class DiscussionActivityTests(TestCase):
    """Distinguish observed activity states and localized meanings."""

    def test_observed_states_have_visible_labels(self) -> None:
        """Label observed recent or active topics."""
        cases = (
            ("ordinary", _stamp(days=8), 2, 2, ""),
            ("recent", _stamp(hours=1), 1, 1, "New topic"),
            ("hot", _stamp(days=8), 3, 10, "Active topic"),
            ("recent-hot", _stamp(hours=1), 3, 10, "New and active"),
        )
        for expected, started, participants, comments, label in cases:
            with self.subTest(state=expected):
                result = _chip(
                    started=started,
                    latest=_stamp(hours=1),
                    participants=participants,
                    comments=comments,
                )
                assert result == (expected, label)

    def test_new_discussion_depends_only_on_its_start(self) -> None:
        """Include starts at the exact 48-hour boundary."""
        cases = (
            (_stamp(days=2), _stamp(), 1, 1, "recent"),
            (_stamp(days=2, seconds=1), _stamp(), 1, 2, "ordinary"),
            (_stamp(), _stamp(), 1, 1, "recent"),
            (_stamp(hours=1), None, None, None, "recent"),
            (_stamp(hours=1), _stamp(seconds=-1), 3, 10, "recent"),
            (_stamp(seconds=-1), _stamp(), 1, 2, "ordinary"),
            (None, _stamp(), 1, 2, "ordinary"),
            ("not a timestamp", _stamp(), 1, 2, "ordinary"),
        )
        for started, latest, participants, comments, expected in cases:
            with self.subTest(started=started, latest=latest):
                state, _ = _chip(
                    started=started,
                    latest=latest,
                    participants=participants,
                    comments=comments,
                )
                assert state == expected

    def test_hot_discussion_retains_comment_and_count_thresholds(self) -> None:
        """Use whole-section counts and an exact seven-day window."""
        cases = (
            (_stamp(days=7), 3, 10, "hot"),
            (_stamp(days=7, seconds=1), 3, 10, "ordinary"),
            (_stamp(days=2), 2, 10, "ordinary"),
            (_stamp(days=2), 3, 9, "ordinary"),
            (_stamp(), None, 10, "ordinary"),
            (_stamp(), 3, None, "ordinary"),
            (None, 3, 10, "ordinary"),
            ("not a timestamp", 3, 10, "ordinary"),
            (_stamp(seconds=-1), 3, 10, "ordinary"),
        )
        for latest, participants, comments, expected in cases:
            with self.subTest(latest=latest, counts=(participants, comments)):
                state, _ = _chip(
                    started=_stamp(days=10),
                    latest=latest,
                    participants=participants,
                    comments=comments,
                )
                assert state == expected

    def test_visible_text_is_localized(self) -> None:
        """Expose a short name for the activity in each locale."""
        descriptions = set()
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                _, label = _chip(
                    started=_stamp(hours=2),
                    latest=_stamp(),
                    participants=3,
                    comments=10,
                    locale=locale,
                )
                interface = Interface(locale)
                expected = interface.text("reviews.activity_recent_hot")
                assert label == expected
                descriptions.add(expected)
        assert len(descriptions) == 3
