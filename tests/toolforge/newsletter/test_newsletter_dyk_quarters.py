"""Verify annual DYK appearances and saved first-appearance counts."""

# Dates and counters express exact reporting boundary expectations.

from __future__ import annotations

import datetime as dt
from copy import deepcopy
from unittest import TestCase

import polars as pl

from data.newsletter.schema import valid_newsletter
from newsletter.test_newsletter_data import Reader
from shared.newsletter import Issue
from tasks.zhwiki.legacy.newsletter_figures import prepare_dyk_series
from tasks.zhwiki.newsletter.annual import (
    prepare_dyk_years,
    prepare_year_dyk_current,
    prepare_year_dyk_quarters,
)
from tasks.zhwiki.newsletter.collection import collect_source_facts
from updater.services.newsletter_editorial import render_annual_feature


def _events() -> pl.DataFrame:
    """Supply earlier, repeated, and quarterly DYK milestones.

    Returns:
        Complete synthetic event history with explicit nullable dates.
    """
    return pl.DataFrame({
        "title": [
            "Old",
            "Old",
            "March",
            "March",
            "April",
            "September",
            "December",
            "Next year",
            "Quality",
            "Undated",
        ],
        "date": [
            dt.date(2025, 12, 31),
            dt.date(2026, 1, 10),
            dt.date(2026, 3, 31),
            dt.date(2026, 4, 1),
            dt.date(2026, 4, 1),
            dt.date(2026, 9, 30),
            dt.date(2026, 12, 31),
            dt.date(2027, 1, 1),
            dt.date(2026, 1, 1),
            None,
        ],
        "kind": ["dyk"] * 8 + ["quality", "dyk"],
        "grade": [None] * 8 + ["GA", None],
        "action": [None] * 8 + ["added", None],
        "revision_id": [1] * 10,
    })


class NewsletterDykYearTests(TestCase):
    """Count every distinct dated appearance of current members."""

    @staticmethod
    def test_repeats_count_across_and_within_calendar_years() -> None:
        """Count each date once and use the exclusive annual cutoff."""
        events = _events()
        duplicate = events.filter(pl.col("title") == "March")
        history = pl.concat([events, duplicate]).reverse()
        assert prepare_dyk_years(history, dt.date(2027, 1, 1)) == [
            {"year": 2025, "count": 1},
            {"year": 2026, "count": 6},
        ]
        # Old appeared again this year. March and April have April 1
        # notices, which remain outside an April 1 observation.
        assert prepare_dyk_years(history, dt.date(2026, 4, 1)) == [
            {"year": 2025, "count": 1},
            {"year": 2026, "count": 2},
        ]

    @staticmethod
    def test_identity_follows_ids_then_falls_back_to_titles() -> None:
        """Keep distinct IDs and merge renamed same-day notices."""
        day = dt.date(2024, 3, 18)
        events = pl.DataFrame({
            "page_id": [1, 1, 2, None, None, None],
            "title": ["Old", "New", "New", "Alpha", "Beta", "Beta"],
            "kind": ["dyk"] * 6,
            "date": [day] * 6,
        })
        assert prepare_dyk_years(events, dt.date(2026, 12, 1)) == [
            {"year": 2024, "count": 4},
            {"year": 2025, "count": 0},
            {"year": 2026, "count": 0},
        ]

    @staticmethod
    def test_empty_evidence_and_unavailable_histories_differ() -> None:
        """Keep observed zero counts without guessing earlier years."""
        through = dt.date(2027, 1, 1)
        assert prepare_dyk_years(None, through) is None
        assert prepare_dyk_years(_events().clear(), through) == [
            {"year": 2026, "count": 0},
        ]

    @staticmethod
    def test_register_headline_cannot_supply_annual_events() -> None:
        """Only an explicit zero can establish an empty register."""
        for total, expected in (
            (1484, None),
            (0, [{"year": 2026, "count": 0}]),
        ):
            reader = Reader()
            reader.dyk_text = (
                f'<!-- aranami begin="dyk" -->共計{total:,}篇條目\n'
                '<!-- aranami end="dyk" -->'
            )
            result = collect_source_facts(
                reader,
                now=dt.datetime(2026, 4, 1, tzinfo=dt.UTC),
            )
            assert (
                result["issues"]["2027-01"]["year_review"]["dyk_years"]
                == expected
            )

    @staticmethod
    def test_collector_uses_current_members_for_dyk_history() -> None:
        """Leave former members out of the annual DYK series."""
        all_members = _events()
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2027, 1, 3, tzinfo=dt.UTC),
            article_history=all_members.filter(pl.col("title") != "Old"),
            quality_history=all_members,
        )
        review = result["issues"]["2027-01"]["year_review"]
        assert review["dyk_years"] == [{"year": 2026, "count": 5}]
        assert valid_newsletter(result)

    @staticmethod
    def test_register_fallback_preserves_earlier_appearances() -> None:
        """Use all register dates but list only the reviewed year."""
        reader = Reader()
        reader.dyk_text = """<!-- aranami begin="dyk" -->
# {{PJ:VG/DYK/item|Game|GA|date=2023-12-31、2026-01-01、2026-03-15}}
# {{PJ:VG/DYK/item|Game|GA|date=2026-03-15、2026-04-01、日期不詳}}
<!-- aranami end="dyk" -->"""
        result = collect_source_facts(
            reader,
            now=dt.datetime(2026, 4, 1, tzinfo=dt.UTC),
        )
        review = result["issues"]["2027-01"]["year_review"]
        assert review["dyk_years"] == [
            {"year": 2023, "count": 1},
            {"year": 2024, "count": 0},
            {"year": 2025, "count": 0},
            {"year": 2026, "count": 2},
        ]
        assert [row["date"] for row in review["dyk"]] == [
            "2026-01-01",
            "2026-03-15",
        ]
        assert valid_newsletter(result)


class NewsletterDykQuarterTests(TestCase):
    """Count first DYK appearances at completed quarter ends."""

    @staticmethod
    def test_quarters_count_first_appearances_and_exclude_future() -> None:
        """Exclude repeats, older subjects, and incomplete quarters."""
        events, issue = _events(), Issue(2027, 1)
        expected = [
            {"date": "2026-03-31", "count": 1},
            {"date": "2026-06-30", "count": 2},
            {"date": "2026-09-30", "count": 3},
            {"date": "2026-12-31", "count": 4},
        ]
        for through, length in (
            (dt.date(2026, 1, 1), 0),
            (dt.date(2026, 3, 31), 0),
            (dt.date(2026, 4, 1), 1),
            (dt.date(2026, 6, 30), 1),
            (dt.date(2026, 7, 1), 2),
            (dt.date(2026, 10, 1), 3),
            (dt.date(2026, 12, 31), 3),
            (dt.date(2027, 1, 1), 4),
        ):
            assert (
                prepare_year_dyk_quarters(events, issue, through)
                == expected[:length]
            )

    @staticmethod
    def test_unavailable_and_observed_empty_histories_differ() -> None:
        """Distinguish missing histories from observed empty ones."""
        issue, through = Issue(2027, 1), dt.date(2026, 7, 1)
        assert prepare_year_dyk_quarters(None, issue, through) is None
        assert prepare_year_dyk_quarters(
            _events().clear(),
            issue,
            through,
        ) == [
            {"date": "2026-03-31", "count": 0},
            {"date": "2026-06-30", "count": 0},
        ]

    @staticmethod
    def test_collector_saves_and_validates_completed_quarters() -> None:
        """Validate saved dates, cumulative counts, and shapes."""
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2026, 10, 31, tzinfo=dt.UTC),
            article_history=_events(),
        )
        quarters = result["issues"]["2027-01"]["year_review"][
            "dyk_new_quarters"
        ]
        assert quarters == [
            {"date": "2026-03-31", "count": 1},
            {"date": "2026-06-30", "count": 2},
            {"date": "2026-09-30", "count": 3},
        ]
        assert valid_newsletter(result)
        for invalid in (
            quarters[:-1],
            [*quarters, {"date": "2026-12-31", "count": 4}],
            [{"date": "2026-03-31", "count": -1}, *quarters[1:]],
            [{"date": "2026-03-31", "count": True}, *quarters[1:]],
            [quarters[1], quarters[0], quarters[2]],
            [quarters[0], {"date": "2026-06-30", "count": 0}, quarters[2]],
            "unavailable",
        ):
            changed = deepcopy(result)
            changed["issues"]["2027-01"]["year_review"]["dyk_new_quarters"] = (
                invalid
            )
            assert not valid_newsletter(changed)
        legacy = deepcopy(result)
        del legacy["issues"]["2027-01"]["year_review"]["dyk_new_quarters"]
        assert valid_newsletter(legacy)


class NewsletterDykCurrentTests(TestCase):
    """Extend completed quarters with the latest observed DYK point."""

    @staticmethod
    def test_current_counts_include_today_without_repeats_or_future() -> None:
        """Count first DYK appearances through the inclusive UTC day."""
        issue = Issue(2027, 1)
        for day, count in (
            (dt.date(2026, 1, 1), 0),
            (dt.date(2026, 3, 30), 0),
            (dt.date(2026, 3, 31), 1),
            (dt.date(2026, 4, 1), 2),
            (dt.date(2026, 9, 30), 3),
            (dt.date(2026, 11, 1), 3),
            (dt.date(2026, 12, 31), 4),
            (dt.date(2027, 1, 3), 4),
        ):
            expected = min(day, dt.date(2026, 12, 31)).isoformat()
            assert prepare_year_dyk_current(_events(), issue, day) == {
                "date": expected,
                "count": count,
            }

    @staticmethod
    def test_unavailable_and_empty_current_observations_differ() -> None:
        """Distinguish missing history from observed empty counts."""
        issue, day = Issue(2027, 1), dt.date(2026, 11, 1)
        assert prepare_year_dyk_current(None, issue, day) is None
        assert prepare_year_dyk_current(_events().clear(), issue, day) == {
            "date": "2026-11-01",
            "count": 0,
        }
        assert (
            prepare_year_dyk_current(_events(), issue, dt.date(2025, 12, 31))
            is None
        )

    @staticmethod
    def test_collector_saves_inclusive_current_point_and_legacy_reads() -> (
        None
    ):
        """Save today's point despite the exclusive event cutoff."""
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2026, 4, 1, 12, tzinfo=dt.UTC),
            article_history=_events(),
        )
        annual = result["issues"]["2027-01"]["year_review"]
        assert annual["dyk_new_quarters"] == [
            {"date": "2026-03-31", "count": 1},
        ]
        assert annual["dyk_current"] == {"date": "2026-04-01", "count": 2}
        assert valid_newsletter(result)
        for invalid in (
            {"date": "2026-03-31", "count": 2},
            {"date": "2026-04-02", "count": 2},
            {"date": "2026-04-01", "count": 0},
            {"date": "2026-04-01", "count": -1},
            {"date": "2026-04-01", "count": True},
            {"date": "2026-04-01", "count": 10_000_001},
            {"date": "2026-04-01", "count": 2, "extra": 1},
            "unavailable",
        ):
            changed = deepcopy(result)
            changed["issues"]["2027-01"]["year_review"]["dyk_current"] = (
                invalid
            )
            assert not valid_newsletter(changed)
        for legacy_value in (None, "absent"):
            legacy = deepcopy(result)
            if legacy_value is None:
                legacy["issues"]["2027-01"]["year_review"]["dyk_current"] = (
                    None
                )
            else:
                del legacy["issues"]["2027-01"]["year_review"]["dyk_current"]
            assert valid_newsletter(legacy)

    @staticmethod
    def test_saved_series_keeps_quarters_and_appends_today_once() -> None:
        """Keep the legacy cumulative series through December 31."""
        issue = Issue(2027, 1)
        for day, expected in (
            (dt.date(2026, 3, 31), ["2026-03-31"]),
            (dt.date(2026, 4, 1), ["2026-03-31", "2026-04-01"]),
            (
                dt.date(2026, 11, 1),
                ["2026-03-31", "2026-06-30", "2026-09-30", "2026-11-01"],
            ),
            (
                dt.date(2026, 12, 31),
                ["2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31"],
            ),
            (
                dt.date(2027, 1, 3),
                ["2026-03-31", "2026-06-30", "2026-09-30", "2026-12-31"],
            ),
        ):
            review = {
                "dyk_new_quarters": prepare_year_dyk_quarters(
                    _events(),
                    issue,
                    min(day, issue.end),
                ),
                "dyk_current": prepare_year_dyk_current(_events(), issue, day),
            }
            series = prepare_dyk_series(review, issue.year - 1)
            points = {row["date"]: row["count"] for row in series}
            assert len(points) == len(series)
            assert [
                date for date in points if date.startswith("2026-")
            ] == expected
            baseline = points["2025-12-31"]
            assert (
                points[expected[-1]] - baseline
                == review["dyk_current"]["count"]
            )

    @staticmethod
    def test_closed_year_point_matches_final_quarter_and_null_history() -> (
        None
    ):
        """Keep one final count and preserve unavailable histories."""
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2027, 1, 3, tzinfo=dt.UTC),
            article_history=_events(),
        )
        annual = result["issues"]["2027-01"]["year_review"]
        assert annual["dyk_current"] == {"date": "2026-12-31", "count": 4}
        assert annual["dyk_new_quarters"][-1] == annual["dyk_current"]
        assert valid_newsletter(result)
        annual["dyk_current"]["count"] += 1
        assert not valid_newsletter(result)
        missing = collect_source_facts(
            Reader(),
            now=dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
        )
        assert (
            missing["issues"]["2027-01"]["year_review"]["dyk_current"] is None
        )
        assert valid_newsletter(missing)

    @staticmethod
    def test_current_point_requires_supported_historical_baseline() -> None:
        """Leave unsupported years unextended and old facts readable."""
        review = {"dyk_current": {"date": "2027-11-01", "count": 12}}
        review["dyk_series"] = prepare_dyk_series(review, 2027)
        assert review["dyk_series"]
        assert "2027-11-01" not in {
            row["date"] for row in review["dyk_series"]
        }
        legacy = render_annual_feature(
            Issue(2027, 1),
            {
                "dyk_new_quarters": [{"date": "2026-03-31", "count": 1}],
                "dyk_series": review["dyk_series"],
                "creation_years": [{"year": 2026, "count": 200}],
            },
        )
        assert "|annual_trends|" not in legacy
        assert (
            "尚未取得歷年新條目推薦入選次數與條目建立年份的完整資料。"
            in legacy
        )
