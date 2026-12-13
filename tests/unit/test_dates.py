"""Verify calendar dates and explicit timestamp offsets."""

from datetime import UTC, date, datetime, timedelta
from unittest import TestCase

from shared.support.dates import (
    parse_complete_date,
    parse_date,
    parse_iso_date,
)
from shared.support.timestamps import (
    parse_aware_timestamp,
    parse_utc_timestamp,
)


class TestISODate(TestCase):
    """Verify canonical machine fields independently of source prose."""

    @staticmethod
    def test_iso_date_accepts_full_calendar_days() -> None:
        """Accept leap days and the complete supported year range."""
        assert parse_iso_date("0001-01-01") == date.min
        assert parse_iso_date("2024-02-29") == date(2024, 2, 29)
        assert parse_iso_date("9999-12-31") == date.max

    @staticmethod
    def test_iso_date_rejects_other_forms_and_invalid_days() -> None:
        """Reject other formats and invalid dates."""
        for value in (
            None,
            20240229,
            date(2024, 2, 29),
            "",
            "20240229",
            "2024-W09-4",
            "2024-02",
            "2024-02-29T00:00:00Z",
            "2024-2-29",
            "2024-02-29 ",
            "2023-02-29",
        ):
            assert parse_iso_date(value) is None


class TestCompleteDates(TestCase):
    """Keep complete observations separate from partial dates."""

    @staticmethod
    def test_partial_dates_only_use_defaults_with_partial_api() -> None:
        """Reject inferred calendar parts in complete observations."""
        cases = {
            "2024": date(2024, 1, 1),
            "January 2024": date(2024, 1, 1),
            "2024-02": date(2024, 2, 1),
            "2024年2月": date(2024, 2, 1),
        }
        for text, expected in cases.items():
            assert parse_date(text) == expected
            assert parse_complete_date(text) is None
        for text in ("January 3", "2月29日", "12:34 UTC"):
            assert parse_complete_date(text) is None

    @staticmethod
    def test_complete_english_chinese_and_numeric_dates() -> None:
        """Read complete dates with consistent month-first rules."""
        cases = {
            "2024-02-29": date(2024, 2, 29),
            "2024年2月29日": date(2024, 2, 29),
            "29 February 2024": date(2024, 2, 29),
            "Feb 29, 2024": date(2024, 2, 29),
            "2/29/2024": date(2024, 2, 29),
            "29/2/2024": date(2024, 2, 29),
            "03/04/2024": date(2024, 3, 4),
            "Promoted on 29 February 2024 (UTC)": date(2024, 2, 29),
            "2024-02-29T12:34:56Z": date(2024, 2, 29),
        }
        assert {text: parse_complete_date(text) for text in cases} == cases

    @staticmethod
    def test_invalid_dates_and_missing_observations_remain_unknown() -> None:
        """Reject invalid leap dates and noncalendar values."""
        for text in (
            None,
            "",
            "unresolved",
            "2023-02-29",
            "2024-02-30",
            "2024年13月1日",
            "February 30, 2024",
            "99999-12-12",
        ):
            assert parse_complete_date(text) is None


class TestTimestamps(TestCase):
    """Distinguish source offsets from UTC storage requirements."""

    @staticmethod
    def test_source_offset_is_preserved() -> None:
        """Accept nonzero offsets through the offset-aware parser."""
        source = "2026-11-22T09:14:30+08:00"
        instant = parse_aware_timestamp(source)
        assert instant is not None
        assert instant.utcoffset() == timedelta(hours=8)
        assert instant.isoformat() == source
        assert parse_utc_timestamp(source) is None

    @staticmethod
    def test_utc_offsets_preserve_fractional_seconds() -> None:
        """Preserve fractional precision for both UTC suffixes."""
        expected = datetime(2026, 11, 22, 1, 14, 30, 654321, tzinfo=UTC)
        for suffix in ("Z", "+00:00"):
            value = f"2026-11-22T01:14:30.654321{suffix}"
            assert parse_aware_timestamp(value) == expected
            assert parse_utc_timestamp(value) == expected

    @staticmethod
    def test_missing_invalid_and_naive_values() -> None:
        """Keep fields without a valid offset-aware instant unknown."""
        for value in (
            None,
            3,
            "",
            "2026-02-30T01:14:30Z",
            "2026-11-22T01:14:30",
        ):
            assert parse_aware_timestamp(value) is None
            assert parse_utc_timestamp(value) is None
