"""Verify visible source-type labels on the merged homepage showcase."""

import datetime as dt
import re
from html import unescape
from unittest import TestCase

from webservice.pages import render_dashboard
from webservice.presentation import Interface, homepage_sections, relative_date

_NOW = dt.datetime(2026, 11, 9, 14, tzinfo=dt.UTC)
_DISPLAY_COUNT = 4


def _item(title: str, day: str, **extra: object) -> dict:
    """Create appearance evidence whose current assessment differs.

    Returns:
        A saved article record with an explicit observed source date.
    """
    return {
        "title": title,
        "url": "https://zh.wikipedia.org/wiki/" + title,
        "date": day,
        "assessment_class": "Stub",
        "assessment_importance": "Low",
        "extract": "A complete introduction.",
        **extra,
    }


def _snapshot() -> dict:
    """Build six distinct source types with retained display dates.

    Returns:
        Complete showcase observations independent of assessment class.
    """
    return {
        "homepage": {
            "featured": [
                _item("Featured article", "2026-10-29", kind="fa"),
                _item("Featured list", "2026-11-08", kind="fl"),
            ],
            "good": [_item("Good article", "2026-11-03")],
            "news": [_item("News article", "2026-11-09")],
            "history": [_item("Anniversary article", "2026-11-09")],
            "dyk": [_item("DYK article", "2026-11-08", kind="fa")],
        },
        "pageviews": {"items": []},
    }


def _showcase(
    snapshot: dict,
    locale: str,
    *,
    forecasts: dict | None = None,
) -> str:
    """Render only the showcase region using saved data.

    Returns:
        Escaped source-type markup and its confirmed or forecast dates.
    """
    output = render_dashboard(
        snapshot,
        {},
        {},
        locale,
        _NOW,
        forecasts=forecasts,
    )
    return output.split('id="homepage-recognized"', 1)[1].split(
        "</section>",
        1,
    )[0]


def _labels(output: str) -> list[str]:
    """Read visible full source names from the showcase.

    Returns:
        Decoded labels without abbreviation-only tooltips.
    """
    return [
        unescape(label)
        for label in re.findall(
            r'<li class="homepage-type">([^<]+)</li>',
            output,
        )
    ]


class TestShowcaseTypes(TestCase):
    """Keep homepage source categories separate from assessments."""

    @staticmethod
    def test_all_six_types_have_visible_localized_full_names() -> None:
        """Show full source names in every interface language."""
        for locale in ("en", "zh-hans", "zh-hant"):
            for omit_news in (False, True):
                snapshot = _snapshot()
                if omit_news:
                    snapshot["homepage"]["news"] = []
                    snapshot["homepage"]["history"] = []
                output = _showcase(snapshot, locale)
                labels = _labels(output)
                assert len(labels) == _DISPLAY_COUNT
                interface = Interface(locale)
                assert set(labels) == {
                    interface.text("homepage.type." + code.lower())
                    for code in (
                        ("TFA", "TFL", "TGA", "DYK")
                        if omit_news
                        else ("TFL", "DYK", "ITN", "OTD")
                    )
                }
                assert '<abbr class="homepage-type"' not in output
                dates = re.findall(
                    r'<time datetime="(\d{4}-\d{2}-\d{2})">([^<]+)</time>',
                    output,
                )
                assert len(dates) == len(labels)
                assert all(
                    label
                    == interface.text(
                        "date.with_relative",
                        date=interface.date(day, compact=True),
                        relative=relative_date(day, interface, _NOW),
                    )
                    for day, label in dates
                )

    @staticmethod
    def test_retained_past_appearances_keep_their_actual_dates() -> None:
        """Keep historical badges beside their saved display dates."""
        snapshot = _snapshot()
        snapshot["homepage"]["news"] = []
        snapshot["homepage"]["history"] = []
        sections = homepage_sections(snapshot, _NOW)
        items = next(
            section["items"]
            for section in sections
            if section["key"] == "recognized"
        )
        assert len(items) == _DISPLAY_COUNT
        assert {row["kind"] for row in items} == {
            "fa",
            "fl",
            "ga",
            "dyk",
        }
        output = _showcase(snapshot, "en")
        assert 'datetime="2026-10-29"' in output
        assert 'datetime="2026-11-03"' in output
        assert "recorded main-page appearance" not in output
        assert "currently" not in output.lower()
        assert "Today's featured article" in unescape(output)
        assert "Today's good article" in unescape(output)

    @staticmethod
    def test_unspecified_featured_kind_has_no_invented_type() -> None:
        """Do not guess the type of an unspecified featured slot."""
        snapshot = _snapshot()
        snapshot["homepage"]["news"] = []
        snapshot["homepage"]["history"] = []
        snapshot["homepage"]["featured"][0].pop("kind")
        snapshot["homepage"]["featured"][0]["assessment_class"] = "FA"
        output = _showcase(snapshot, "zh-hant")
        labels = _labels(output)
        interface = Interface("zh-hant")
        assert interface.text("homepage.type.tfa") not in labels
        assert interface.text("homepage.type.tfl") in labels

    @staticmethod
    def test_a_new_appearance_leads_the_saved_candidates() -> None:
        """Retain older candidates when a new appearance is saved."""
        snapshot = _snapshot()
        later = dt.datetime(2027, 2, 3, 12, tzinfo=dt.UTC)
        original = homepage_sections(snapshot, _NOW)
        assert homepage_sections(snapshot, later) == original
        snapshot["homepage"]["dyk"].append(
            _item("Replacement DYK", later.date().isoformat()),
        )
        items = homepage_sections(snapshot, later)[0]["items"]
        assert [row["title"] for row in items] == [
            "Replacement DYK",
            *[row["title"] for row in original[0]["items"]],
        ]

    @staticmethod
    def test_upcoming_appearances_lead_confirmed_candidates() -> None:
        """Order upcoming slots before all available confirmations."""
        snapshot = _snapshot()
        snapshot["homepage"]["dyk"].append(
            _item("Already displayed", "2026-11-09"),
        )
        forecasts = {
            "upcoming": [
                _item(title, day, kind=kind, date_kind="scheduled")
                for title, day, kind in (
                    ("Scheduled list", "2026-11-10", "fl"),
                    ("Scheduled good article", "2026-11-11", "ga"),
                    ("Out of range", "2026-11-12", "fa"),
                )
            ],
            "history": [
                _item(
                    "Scheduled anniversary",
                    "2026-11-11",
                    date_kind="scheduled",
                ),
            ],
            "dyk": [
                _item(
                    title,
                    day,
                    date_kind="estimated",
                    scheduled_at=f"{day}T{hour}:00:00Z",
                    schedule_basis="source-order-cadence-estimate",
                )
                for title, day, hour in (
                    ("Expired estimate", "2026-11-09", "13"),
                    ("Already displayed", "2026-11-09", "16"),
                    ("Pending today", "2026-11-09", "18"),
                    ("Pending later", "2026-11-13", "06"),
                )
            ],
        }
        confirmed = homepage_sections(snapshot, _NOW)[0]["items"]
        rows = homepage_sections(snapshot, _NOW, forecasts=forecasts)[0][
            "items"
        ]
        upcoming = [
            "Pending today",
            "Scheduled list",
            "Scheduled anniversary",
            "Scheduled good article",
            "Pending later",
        ]
        assert [row["title"] for row in rows] == [
            *upcoming,
            *(row["title"] for row in confirmed),
        ]
        forecasts["dyk"] = forecasts["dyk"][:-1]
        mixed = homepage_sections(snapshot, _NOW, forecasts=forecasts)[0][
            "items"
        ]
        assert [row["title"] for row in mixed] == [
            *upcoming[:-1],
            *(row["title"] for row in confirmed),
        ]
        output = _showcase(snapshot, "zh-hans", forecasts=forecasts)
        assert "预计2026年11月9日" in output
        assert "预定于2026年11月11日" in output

    @staticmethod
    def test_only_actual_dates_enter_in_timestamp_order() -> None:
        """Rank confirmed appearances by time within the day."""
        now = dt.datetime(2026, 11, 12, 12, tzinfo=dt.UTC)
        snapshot = {
            "homepage": {
                "featured": [_item("Old featured", "2026-10-13", kind="fa")],
                "upcoming": [
                    _item(
                        "Unconfirmed featured",
                        "2026-11-10",
                        kind="fa",
                        date_kind="scheduled",
                    ),
                ],
                "news": [
                    _item(
                        "Returning article",
                        "2026-11-09",
                        date_kind="appearance",
                        appeared_at="2026-11-09T09:00:00Z",
                    ),
                    _item(
                        "Unknown start",
                        "2026-11-11",
                        date_kind="window_start",
                    ),
                ],
                "history": [
                    _item(
                        "Unconfirmed anniversary",
                        "2026-11-12",
                        date_kind="scheduled",
                    ),
                ],
                "dyk": [
                    _item(
                        "Unconfirmed DYK",
                        "2026-11-11",
                        date_kind="estimated",
                    ),
                    _item(
                        "New DYK",
                        "2026-11-09",
                        date_kind="appearance",
                        appeared_at="2026-11-09T10:00:00Z",
                    ),
                    _item("Returning article", "2026-11-08"),
                ],
            },
        }
        sections = homepage_sections(snapshot, now)
        rows = next(
            row["items"] for row in sections if row["key"] == "recognized"
        )
        assert [row["title"] for row in rows] == [
            "New DYK",
            "Returning article",
            "Old featured",
        ]
        assert [row["kind"] for row in rows] == ["dyk", "news", "fa"]
