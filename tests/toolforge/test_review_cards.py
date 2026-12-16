"""Verify ordinary review indicators from saved source facts."""

# Counts, byte lengths and timestamps define the card contract.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
import re
from html import unescape
from unittest import TestCase

from webservice.browser import browser_document
from webservice.pages import render_dashboard, render_reader_observations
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


def read_review_times(section: str) -> list[tuple[str, str, str]]:
    """Read exact timestamps and descriptions from the card footer.

    Returns:
        Source value, popover text and the age inside the trigger.
    """
    times = []
    for indicator in re.findall(
        r'<li data-review-event="[^"]+">(.*?)</li>',
        section,
    ):
        time = re.search(
            r'<time\b[^>]* datetime="([^"]+)"[^>]*>(.*?)</time>', indicator
        )
        detail = re.search(
            r'<span id="([^"]+)" popover="auto" role="tooltip">(.*?)</span>',
            indicator,
        )
        assert time is not None
        assert detail is not None
        assert f'popovertarget="{detail[1]}"' in time[2]
        assert f'aria-describedby="{detail[1]}"' in time[2]
        trigger = re.search(r"<button\b[^>]*>(.*?)</button>", time[2])
        assert trigger is not None
        times.append((time[1], detail[2], trigger[1]))
    return times


class ReviewCardTests(TestCase):
    """Keep review facts visible without inventing responses."""

    @staticmethod
    def test_nomination_and_original_appear_together() -> None:
        """Keep completed reviews while a second article is pending."""
        nomination = _row(
            title="海猫络合物",
            url="https://zh.wikipedia.org/wiki/海猫络合物",
            review_url="https://zh.wikipedia.org/wiki/Wikipedia:DYK#New",
            review_type="dykc",
            extract_pending=True,
        )
        rows = [_row(extract_zh="Completed."), nomination]
        snapshot = {"reviews": {"items": rows}}
        for ready in (False, True):
            if ready:
                del nomination["extract_pending"]
                nomination["extract_zh"] = "Game producer."
            for locale in ("zh", "zh-hans", "zh-hant", "en"):
                args = (snapshot, {}, {}, locale, _NOW)
                for output in (
                    render_dashboard(*args),
                    render_reader_observations("/", snapshot, locale, _NOW),
                ):
                    section = output.split('id="reviews"', 1)[1].split(
                        "</section>", 1
                    )[0]
                    assert "Completed." in section
                    assert ("Wikipedia:DYK#New" in section) is ready
                    assert ("Game producer." in section) is ready
                    assert 'id="project-activity-dykc"' in output
                with browser_document("/?render=html", data_only=True):
                    model = json.loads(render_dashboard(*args))
                cards = model["context"]["reviews"]["cards"]
                assert [card["extract"] for card in cards] == (
                    ["Completed.", "Game producer."]
                    if ready
                    else ["Completed."]
                )
                assert len(rows) == 2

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
                times = read_review_times(section)
                assert len(times) == 2
                assert [value for value, *_ in times] == [_OPENED, _OPENED]
                assert "OpeningEditor" in times[0][1]
                assert "OpeningEditor" in times[1][1]
                assert action in times[1][1]
                assert utc_time(_OPENED) in times[1][1]
                assert utc_time(_OPENED, seconds=True) not in times[1][1]
                interface = Interface(locale)
                label = interface.text("reviews.replied_label")
                assert re.search(
                    rf'<a href="{re.escape(_LATEST_URL)}"[^>]*>{label}</a>',
                    section,
                )
                person = interface.text("reviews.participant_count", count=1)
                comment = interface.text("reviews.comments", count=1)
                size = interface.text(
                    "reviews.section_size", size="35\u00a0kB"
                )
                assert (
                    f'<li class="review-participants">{person}</li>' in section
                )
                assert f'<li class="review-comments">{comment}</li>' in section
                assert (
                    f'<li class="review-section-size">{size}</li>' in section
                )

    @staticmethod
    def test_project_review_shows_labels_with_separate_controls() -> None:
        """Keep the nomination, last comment and times distinct."""
        section = _section(
            _row(
                review_type="acc",
                started_at="2026-01-01T00:00:00Z",
                latest_comment_at="2026-06-07T00:00:00Z",
                participant_count=5,
                comment_count=48,
                section_bytes=67_000,
            ),
            "zh-hant",
        )
        assert ">專題甲級條目評審</a>" in section
        assert "發起\uff1a<button " in section
        assert (
            f'<a href="{_LATEST_URL}" class="review-timestamp">'
            "最後留言</a>\uff1a<button " in section
        )
        assert [age for _, _, age in read_review_times(section)] == [
            "10個月前",
            "5個月前",
        ]
        assert ">參與者\uff1a5人</li>" in section
        assert ">留言數\uff1a48條</li>" in section
        assert ">討論大小\uff1a67\u00a0kB</li>" in section

    def test_discussion_sizes_use_half_kb_below_one_kb(self) -> None:
        """Keep sub-kilobyte sizes distinct from full kilobytes."""
        for size, expected in (
            (1, "0.5"),
            (540, "0.5"),
            (999, "0.5"),
            (1000, "1"),
            (1001, "2"),
        ):
            with self.subTest(size=size):
                section = _section(_row(section_bytes=size))
                assert f"Discussion size: {expected}\u00a0kB" in section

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
        times = read_review_times(section)
        assert [value for value, *_ in times] == [_OPENED, _LATEST]
        assert "OpeningEditor" in times[-1][1]
        assert "OtherEditor" not in times[-1][1]
        assert f'href="{_LATEST_URL}"' in section
        assert _RESPONSE_URL not in section
        assert row["replied_at"] == _RESPONSE
        assert row["replied_by"] == "OtherEditor"
        solo = _section(_row(latest_comment_at=_LATEST, comment_count=2))
        assert [value for value, *_ in read_review_times(solo)] == [
            _OPENED,
            _LATEST,
        ]
        assert "Participants: 1" in solo
        assert "Comments: 2" in solo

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
        assert [value for value, *_ in read_review_times(legacy)] == [
            _OPENED,
            _RESPONSE,
        ]
        assert "OtherEditor" in read_review_times(legacy)[-1][1]
        assert f'href="{_RESPONSE_URL}"' in legacy
        row.update(
            latest_comment_at=None,
            latest_comment_by=None,
            latest_comment_url=None,
        )
        unknown = _section(row)
        assert [value for value, *_ in read_review_times(unknown)] == [_OPENED]
        assert _RESPONSE_URL not in unknown
        assert "Participants: 2" in unknown
        assert "Comments: 3" in unknown

    @staticmethod
    def test_counts_and_size_survive_unknown_times() -> None:
        """Retain known counts and bytes without guessing any date."""
        row = _row(
            started_at=None,
            latest_comment_at=None,
            latest_comment_by=None,
        )
        section = _section(row)
        assert not read_review_times(section)
        assert "Participants: 1" in section
        assert "Comments: 1" in section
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
        assert not read_review_times(comments_only)
        assert "Comments: 3" in comments_only
        assert 'class="review-participants"' not in comments_only
        assert "kB" not in comments_only
