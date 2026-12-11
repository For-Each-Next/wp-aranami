"""Verify ordinary review indicators from saved source facts."""

# Counts, byte lengths and timestamps define the card contract.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import re
from html import unescape
from unittest import TestCase

from webservice.pages import render_dashboard
from webservice.presentation import Interface, utc_time

_NOW = dt.datetime(2026, 11, 10, 12, tzinfo=dt.UTC)
_OPENED = "2026-11-09T03:04:05.678Z"
_LATEST = "2026-11-10T09:08:07.654Z"
_RESPONSE = "2026-11-09T15:14:13.321Z"
_LATEST_URL = "https://zh.wikipedia.org/wiki/Talk:Game#c-latest"
_RESPONSE_URL = "https://zh.wikipedia.org/wiki/Talk:Game#c-response"


def _row(**changes: object) -> dict:
    """Prepare a first-comment review with independent response facts.

    Returns:
        Source observations that do not imply another editor replied.
    """
    return {
        "title": "Game",
        "url": "https://zh.wikipedia.org/wiki/Game",
        "review_type": "fac",
        "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Review",
        "started_at": _OPENED,
        "nominator": "OpeningEditor",
        "latest_comment_at": _OPENED,
        "latest_comment_by": "OpeningEditor",
        "latest_comment_url": _LATEST_URL,
        "replied_at": None,
        "replied_by": None,
        "replied_url": None,
        "participant_count": 1,
        "comment_count": 1,
        "section_bytes": 35_000,
        **changes,
    }


def _section(row: dict, locale: str = "en") -> str:
    """Render the ordinary review section through the public page view.

    Returns:
        Its HTML with escaped attribute text decoded for assertions.
    """
    output = render_dashboard(
        {"reviews": {"items": [row]}},
        {},
        {},
        locale,
        _NOW,
    )
    return unescape(
        output.split('id="reviews"', 1)[1].split("</section>", 1)[0],
    )


def _times(section: str) -> list[tuple[str, str, str]]:
    """Read exact timestamps and descriptions from the card footer.

    Returns:
        Source value, hover text and visible age.
    """
    times = []
    for indicator in re.findall(
        r'<li data-review-event="[^"]+">(.*?)</li>',
        section,
    ):
        time = re.search(
            r'<time\b[^>]* datetime="([^"]+)"[^>]*>(.*?)</time>', indicator
        )
        title = re.search(r' title="([^"]+)"', indicator)
        assert time is not None
        assert title is not None
        times.append((time[1], title[1], re.sub(r"<[^>]+>", "", time[2])))
    return times


class ReviewCardTests(TestCase):
    """Keep review facts visible without inventing responses."""

    @staticmethod
    def test_legacy_board_link_reaches_the_existing_discussion() -> None:
        """Render the saved parent-board link from an older snapshot."""
        source = "https://zh.wikipedia.org/wiki/Wikipedia:優良條目評選#Game"
        output = render_dashboard(
            {
                "reviews": {
                    "items": [_row(review_type="gan", review_url=source)]
                }
            },
            {},
            {},
            "en",
            _NOW,
        )
        activity = output.split('id="project-activity"', 1)[1].split(
            "</section>",
            1,
        )[0]
        assert f'href="{source}"' in activity

    def test_first_comment_keeps_dates_counts_size_and_author(self) -> None:
        """Show every known indicator for a sole opening comment."""
        for locale, action in (
            ("en", "last comment"),
            ("zh-hans", "最后留言"),
            ("zh-hant", "最後留言"),
        ):
            with self.subTest(locale=locale):
                section = _section(_row(), locale)
                times = _times(section)
                assert len(times) == 2
                assert [value for value, *_ in times] == [_OPENED, _OPENED]
                assert "OpeningEditor" in times[0][1]
                assert "OpeningEditor" in times[1][1]
                assert action in times[1][1]
                assert utc_time(_OPENED) in times[1][1]
                assert utc_time(_OPENED, seconds=True) not in times[1][1]
                interface = Interface(locale)
                phrase = interface.text(
                    "reviews.replied_age",
                    age=interface.text("reviews.age_days", count=1),
                )
                link = re.search(
                    rf'<a href="{re.escape(_LATEST_URL)}"([^>]*)>'
                    rf"{re.escape(phrase)}</a>",
                    section,
                )
                assert link is not None
                assert f'title="{times[1][1]}"' in link[1]
                assert f'data-wiki-time="{times[1][1]}"' in link[1]
                assert 'class="review-timestamp review-date"' in link[1]
                person = interface.text(
                    "reviews.participant_count_one", count=1
                )
                comment = interface.text("reviews.comments_one", count=1)
                assert (
                    f'<li class="review-participants">{person}</li>' in section
                )
                assert f'<li class="review-comments">{comment}</li>' in section
                assert (
                    '<li class="review-section-size">35\u00a0kB</li>'
                    in section
                )

    @staticmethod
    def test_latest_nominator_comment_is_distinct_from_response() -> None:
        """Show the latest comment without rewriting reply facts."""
        row = _row(
            latest_comment_at=_LATEST,
            latest_comment_by="OpeningEditor",
            replied_at=_RESPONSE,
            replied_by="OtherEditor",
            replied_url=_RESPONSE_URL,
            participant_count=2,
            comment_count=3,
        )
        section = _section(row)
        times = _times(section)
        assert [value for value, *_ in times] == [_OPENED, _LATEST]
        assert "OpeningEditor" in times[-1][1]
        assert "OtherEditor" not in times[-1][1]
        assert f'href="{_LATEST_URL}"' in section
        assert _RESPONSE_URL not in section
        assert row["replied_at"] == _RESPONSE
        assert row["replied_by"] == "OtherEditor"
        solo = _section(_row(latest_comment_at=_LATEST, comment_count=2))
        assert [value for value, *_ in _times(solo)] == [_OPENED, _LATEST]
        assert "1 person" in solo
        assert "2 comments" in solo

    @staticmethod
    def test_legacy_reply_fallback_keeps_explicit_unknown() -> None:
        """Fall back only when the latest-comment contract is absent."""
        row = _row(
            replied_at=_RESPONSE,
            replied_by="OtherEditor",
            replied_url=_RESPONSE_URL,
            participant_count=2,
            comment_count=3,
        )
        for key in (
            "latest_comment_at",
            "latest_comment_by",
            "latest_comment_url",
        ):
            row.pop(key)
        legacy = _section(row)
        assert [value for value, *_ in _times(legacy)] == [_OPENED, _RESPONSE]
        assert "OtherEditor" in _times(legacy)[-1][1]
        assert f'href="{_RESPONSE_URL}"' in legacy
        row.update(
            latest_comment_at=None,
            latest_comment_by=None,
            latest_comment_url=None,
        )
        unknown = _section(row)
        assert [value for value, *_ in _times(unknown)] == [_OPENED]
        assert _RESPONSE_URL not in unknown
        assert "2 people" in unknown
        assert "3 comments" in unknown

    @staticmethod
    def test_counts_and_size_survive_unknown_times() -> None:
        """Retain known counts and bytes without guessing any date."""
        row = _row(
            started_at=None,
            latest_comment_at=None,
            latest_comment_by=None,
        )
        section = _section(row)
        assert not _times(section)
        assert "1 person" in section
        assert "1 comment" in section
        assert "35\u00a0kB" in section
        comments_only = _section(
            _row(
                started_at=None,
                latest_comment_at=None,
                latest_comment_by=None,
                participant_count=None,
                comment_count=3,
                section_bytes=None,
            ),
        )
        assert not _times(comments_only)
        assert "3 comments" in comments_only
        assert 'class="review-participants"' not in comments_only
        assert "kB" not in comments_only
