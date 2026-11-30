"""Verify localized author activity and review links."""

from __future__ import annotations

import datetime as dt
import unittest

from webservice.presentation import Interface, title_url
from webservice.quality_authorship import (
    quality_authorship_context,
    review_url,
)

_NOW = dt.datetime(2026, 11, 10, 12, tzinfo=dt.UTC)


def _directory() -> dict:
    """Prepare shared-article evidence with hostile source text.

    Returns:
        Saved input with whole article counts and unknown activity.
    """
    return {
        "available": True,
        "observed_at": "2026-11-10T09:00:00+00:00",
        "authors": [
            {
                "name": 'Editor <&> "name"',
                "last_active": "2026-10-01T15:00:00+00:00",
                "credit": 2,
                "grades": {"FA": 1, "FL": 0, "GA": 1, "Bplus": 0},
                "articles": [
                    {
                        "page_id": 1,
                        "title": "Game <script> & title",
                        "revision_id": 777,
                        "grade": "FA",
                        "date": "2024-01-01",
                        "nomination_link": "#典范条目评选",
                        "coauthor_count": 1,
                        "credit": 1,
                    },
                    {
                        "page_id": 2,
                        "title": "Shared 遊戲",
                        "revision_id": 778,
                        "grade": "GA",
                        "date": "2026-11-09",
                        "nomination_link": "https://zh.wikipedia.org/w/index.php?oldid=123#GA_review",
                        "coauthor_count": 2,
                        "coauthors": ['Editor <&> "name"', "Another <editor>"],
                        "credit": 1,
                    },
                ],
            },
            {
                "name": "Unknown activity",
                "last_active": None,
                "credit": 1,
                "grades": {"FA": 0, "FL": 0, "GA": 1, "Bplus": 0},
                "articles": [],
            },
        ],
    }


class QualityAuthorshipPresentationTests(unittest.TestCase):
    """Describe saved activity and anchored review evidence."""

    @staticmethod
    def test_relative_age_units_and_utc_day_boundaries() -> None:
        """Use shared whole-unit thresholds for the last public edit."""
        for days, english, simplified, traditional in (
            (0, "today", "今日", "今日"),
            (1, "1 day ago", "1日前", "1日前"),
            (6, "6 days ago", "6日前", "6日前"),
            (7, "7 days ago", "7日前", "7日前"),
            (13, "13 days ago", "13日前", "13日前"),
            (14, "14 days ago", "14日前", "14日前"),
            (30, "30 days ago", "30日前", "30日前"),
            (31, "1 month ago", "1个月前", "1個月前"),
            (365, "11 months ago", "11个月前", "11個月前"),
            (366, "1 year ago", "1年前", "1年前"),
            (731, "2 years ago", "2年前", "2年前"),
            (4582, "12 years ago", "12年前", "12年前"),
            (-1, "in 1 day", "1日后", "1日後"),
            (-7, "in 7 days", "7日后", "7日後"),
            (-14, "in 14 days", "14日后", "14日後"),
            (-31, "in 1 month", "1个月后", "1個月後"),
            (-366, "in 1 year", "1年后", "1年後"),
        ):
            source = _directory()
            author = source["authors"][0]
            instant = _NOW - dt.timedelta(days=days)
            author["last_active"] = instant.isoformat()
            for locale, expected in (
                ("en", english),
                ("zh-hans", simplified),
                ("zh-hant", traditional),
            ):
                context = quality_authorship_context(
                    source,
                    Interface(locale),
                    _NOW,
                )
                row = context["quality_authorship"]["authors"][0]
                assert row["last_active"]["age"] == expected

    @staticmethod
    def test_activity_age_keeps_exact_utc_timestamp_tooltip() -> None:
        """Use UTC dates and preserve exact seconds in hover details."""
        source = _directory()
        source["authors"][0]["last_active"] = "2026-11-10T00:30:42+08:00"
        context = quality_authorship_context(
            source,
            Interface("zh-hans"),
            _NOW,
        )
        active = context["quality_authorship"]["authors"][0]["last_active"]
        assert active["value"] == "2026-11-09T16:30:42+00:00"
        assert active["title"] == "2026-11-09 16:30:42 UTC"
        assert active["age"] == "1日前"

    @staticmethod
    def test_review_links_use_original_titles_and_exact_anchors() -> None:
        """Resolve section anchors and preserve pinned review URLs."""
        articles = _directory()["authors"][0]["articles"]
        assert review_url(articles[0]) == (
            title_url("Talk:Game <script> & title")
            + "#%E5%85%B8%E8%8C%83%E6%9D%A1%E7%9B%AE%E8%AF%84%E9%80%89"
        )
        assert review_url(articles[1]) == (
            "https://zh.wikipedia.org/w/index.php?oldid=123#GA_review"
        )

    @staticmethod
    def test_unverified_or_external_review_links_remain_unlinked() -> None:
        """Leave dates unlinked without a verified review anchor."""
        for link in (
            None,
            "",
            "https://other.example/#review",
            "#",
            "#top",
            "https://zh.wikipedia.org/w/index.php?oldid=123#top",
            "javascript:alert(1)",
        ):
            assert (
                review_url({"title": "Example", "nomination_link": link})
                is None
            )
