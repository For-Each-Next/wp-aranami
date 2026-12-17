"""Verify Article history standings and the read-only quality page."""

# Keep the standard-library test entrypoint.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import re
from html import unescape
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

import polars as pl
from starlette.testclient import TestClient

from data import project_data
from data.articles import (
    current_quality,
    enwiki_assessment_dates,
    enwiki_directory,
    history_store,
    quality_analysis,
    quality_history,
    quality_history_annotations,
)
from data.articles.storage import ENGLISH_HISTORY_PATH, HISTORY_PATH
from data.prepared import write_values
from shared.assessment_profiles import assessment_profile
from webservice import quality_history_directory
from webservice.presentation import Interface
from webservice.server import create_app

_OBSERVED = dt.datetime(2026, 3, 1, tzinfo=dt.UTC)
_DIRECTORY_OBSERVED = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)
_ZH_ROUTE = "/quality-history/"
ENGLISH_ROUTE = "/quality-history-enwiki/"
_ARTICLE_ANCHOR = "quality-history-articles"
_POKEMON_PAGE = 41


def save_quality_history_members(runtime: Path) -> None:
    """Save a Chinese catalog and its matching daily taskforce flags."""
    members = [
        (
            _POKEMON_PAGE,
            "寶可夢_Arcade",
            "FA",
            "2026-09-04",
            ["电子游戏/宝可梦工作组"],
        ),
        (
            42,
            "宝可梦_arcade_续集",
            "GA",
            "2026-08-01",
            ["电子游戏/史克威尔艾尼克斯工作组"],
        ),
        (43, "終夜列表", "FL", None, []),
        (44, "普通級別", "B", "2026-01-01", []),
        *(
            (45 + offset, f"Archive_fixture_{offset:02}", "A", None, [])
            for offset in range(10)
        ),
    ]
    articles = pl.DataFrame(
        [
            {
                "page_id": page_id,
                "title": title,
                "grade": grade,
                "importance": "Top" if page_id == _POKEMON_PAGE else "Low",
                "article_revision_id": 1000 + page_id,
                "talk_page_id": 2000 + page_id,
                "talk_revision_id": 3000 + page_id,
                "source_bytes": 1024,
                "listed_date": dt.date.fromisoformat(day) if day else None,
                "observed_at": _DIRECTORY_OBSERVED,
                "measurement_contract": "quality-history-fixture",
            }
            for page_id, title, grade, day, _ in members
        ],
        schema=quality_analysis.ARTICLE_SCHEMA,
    )
    quality_analysis.checkpoint(
        runtime, members=articles, observed_at=_DIRECTORY_OBSERVED
    )
    assert current_quality.refresh_saved_quality(runtime)
    profile = assessment_profile("zhwiki", "电子游戏")
    raw_grades = {label.code: label.raw_value for label in profile.classes}
    project_data.ensure_snapshot(
        "zhwiki",
        "电子游戏",
        _DIRECTORY_OBSERVED.date(),
        load_members=lambda _: (
            pl.DataFrame(
                [
                    {
                        "page_id": page_id,
                        "page_title": title,
                        "page_namespace": 0,
                        "page_is_redirect": 0,
                        "rev_id": 1000 + page_id,
                        "talk_page_id": 2000 + page_id,
                        "talk_page_rev": 3000 + page_id,
                        "pa_class": raw_grades[grade],
                        "pa_importance": "Top"
                        if page_id == _POKEMON_PAGE
                        else "Low",
                        "taskforces": groups,
                    }
                    for page_id, title, grade, _, groups in members
                ],
                schema=project_data.SCHEMA,
            ),
            _DIRECTORY_OBSERVED,
        ),
        runtime=runtime,
        observed_at=_DIRECTORY_OBSERVED,
    )
    quality_history_annotations.save(
        runtime,
        "zhwiki",
        pl.DataFrame(
            [
                {
                    "page_id": _POKEMON_PAGE,
                    "observed_at": _DIRECTORY_OBSERVED,
                    "tags": ["needs-screenshot"],
                }
            ],
            schema=quality_history_annotations.SCHEMA,
        ),
    )


def _section(document: str, heading: str) -> str:
    """Extract a history directory or event section by its heading.

    Returns:
        The test assertions' scoped HTML.
    """
    match = re.search(
        rf'<section\b[^>]*aria-labelledby="{heading}"[^>]*>(.*?)</section>',
        document,
        flags=re.DOTALL,
    )
    assert match is not None
    return match[1]


def _titles(directory: str) -> list[str]:
    """Read article titles from row-header links.

    Returns:
        Visible article labels in the displayed order.
    """
    return [
        unescape(re.sub(r"<[^>]+>", "", title)).strip()
        for title in re.findall(
            r'<th scope="row"(?! class="row-number")[^>]*>(.*?)</th>',
            directory,
            flags=re.DOTALL,
        )
    ]


def _event(grade: str, action: str, day: str | None) -> dict:
    """Make an explicit milestone with an optional recorded date.

    Returns:
        A quality event with the fields retained in Article history.
    """
    return {
        "kind": "quality",
        "grade": grade,
        "action": action,
        "parameter": "action1",
        "date": dt.date.fromisoformat(day) if day else None,
    }


def _snapshot(
    page_id: int, revision_id: int, title: str, *events: dict
) -> dict:
    """Build a saved talk snapshot with reliable source identity.

    Returns:
        The talk snapshot record for the typed history store.
    """
    return {
        "page_id": page_id,
        "title": title,
        "talk_page_id": page_id + 100,
        "revision_id": revision_id,
        "contract": "fixture",
        "observed_at": _OBSERVED,
        "events": [
            {**event, "parameter": f"action{index}"}
            for index, event in enumerate(events, start=1)
        ],
    }


def _prepare(runtime: Path) -> None:
    """Prepare standings from retained histories without a catalog."""
    history_store.merge_save(
        runtime / HISTORY_PATH,
        pl.DataFrame(
            [
                _snapshot(
                    1,
                    101,
                    "Reinstated_article",
                    _event("Bplus", "added", "2018-01-07"),
                    _event("FA", "added", "2020-08-10"),
                    _event("FA", "removed", "2022-02-16"),
                    _event("GA", "added", "2024-04-11"),
                    _event("GA", "added", "2024-05-01"),
                ),
                _snapshot(
                    2,
                    102,
                    "Still_featured",
                    _event("FA", "added", "2020-02-01"),
                    _event("GA", "added", "2020-02-01"),
                    _event("GA", "removed", "2021-01-03"),
                    _event("FL", "removed", None),
                    _event("FA", "removed", "2026-04-01"),
                    _event("GA", "added", "2026-04-01"),
                ),
                _snapshot(
                    3,
                    103,
                    "Recorded_withdrawal",
                    _event("Bplus", "removed", "2020-10-12"),
                    _event("A", "added", "2023-05-13"),
                ),
                _snapshot(
                    4,
                    104,
                    "Same_day_changes",
                    _event("FL", "added", "2024-02-13"),
                    _event("FL", "removed", "2024-02-13"),
                ),
                _snapshot(
                    5,
                    105,
                    "Obsolete_talk_snapshot",
                    _event("FA", "added", "2017-01-01"),
                ),
                _snapshot(5, 106, "Latest_empty_snapshot"),
                _snapshot(
                    6,
                    107,
                    "Premature_date",
                    _event("GA", "removed", "1999-01-01"),
                ),
            ],
            schema=history_store.SCHEMA,
        ),
    )
    quality_history.prepare_directory(runtime)


def _save_english_members(runtime: Path) -> None:
    """Save the English cohort and independent row details."""
    project_data.ensure_snapshot(
        "enwiki",
        "Video games",
        _DIRECTORY_OBSERVED.date(),
        load_members=lambda _: (
            pl.DataFrame(
                [
                    {
                        "page_id": page,
                        "page_title": title,
                        "page_namespace": 0,
                        "page_is_redirect": 0,
                        "rev_id": 1000 + page,
                        "talk_page_id": 2000 + page,
                        "talk_page_rev": 3000 + page,
                        "pa_class": grade,
                        "pa_importance": "High",
                        "taskforces": [],
                    }
                    for page, title, grade in (
                        (201, "Arcade_Quest", "FA"),
                        (202, "arcade_Quest_collection", "FL"),
                        (203, "Quest_spinoff", "GA"),
                        (204, "Arcade_other_game", "B"),
                    )
                ],
                schema=project_data.SCHEMA,
            ),
            _DIRECTORY_OBSERVED,
        ),
        runtime=runtime,
        observed_at=_DIRECTORY_OBSERVED,
    )
    enwiki_directory.checkpoint(
        runtime,
        "details",
        pl.DataFrame(
            [
                {
                    "page_id": page,
                    "rev_id": 1000 + page,
                    "zh_title": title,
                    "zh_class": grade,
                    "scope_at": _DIRECTORY_OBSERVED,
                    "checked_at": _DIRECTORY_OBSERVED,
                    "text_visible": True,
                }
                for page, title, grade in (
                    (201, "街機冒險", "乙级列表"),
                    (203, "冒險外傳", None),
                )
            ],
            schema=enwiki_directory.empty("details").schema,
        ),
    )
    enwiki_assessment_dates.checkpoint(
        runtime,
        pl.DataFrame(
            [
                {
                    "page_id": page,
                    "pa_class": grade,
                    "talk_page_id": 2000 + page,
                    "talk_page_rev": 3000 + page,
                    "parser": "a" * 64,
                    "scope_at": _DIRECTORY_OBSERVED,
                    "observed_at": _DIRECTORY_OBSERVED,
                    "cursor_revision": 3000 + page,
                    "cursor_at": _DIRECTORY_OBSERVED,
                    "expected_revision": 0,
                    "reason": "earliest_visible",
                    "milestone_date": dt.date.fromisoformat(day),
                }
                for page, grade, day in (
                    (201, "FA", "2026-02-14"),
                    (202, "FL", "2022-04-02"),
                )
            ],
            schema=enwiki_assessment_dates.SCHEMA,
        ),
    )
    quality_history_annotations.save(
        runtime,
        "enwiki",
        pl.DataFrame(
            [
                {
                    "page_id": 201,
                    "observed_at": _DIRECTORY_OBSERVED,
                    "tags": ["nintendo", "vital", "needs-photo"],
                }
            ],
            schema=quality_history_annotations.SCHEMA,
        ),
    )


def save_english_quality_history(runtime: Path) -> None:
    """Save English articles and their history projection."""
    _save_english_members(runtime)
    history_store.merge_save(
        runtime / ENGLISH_HISTORY_PATH,
        pl.DataFrame(
            [
                _snapshot(
                    201,
                    3201,
                    "Arcade_Quest",
                    _event("GA", "added", "2020-05-14"),
                    _event("GA", "removed", "2026-02-14"),
                    _event("FA", "added", "2026-02-14"),
                ),
                _snapshot(
                    202,
                    3202,
                    "arcade_Quest_collection",
                    _event("FL", "added", "2022-04-02"),
                ),
                _snapshot(
                    203,
                    3203,
                    "Quest_spinoff",
                    _event("GA", "added", "2025-10-18"),
                ),
                _snapshot(
                    205,
                    3205,
                    "Previously_listed_game",
                    _event("GA", "added", "2024-01-01"),
                    _event("GA", "removed", "2026-01-07"),
                ),
            ],
            schema=history_store.SCHEMA,
        ),
    )
    quality_history.prepare_directory(runtime, wiki="enwiki")


class QualityHistoryTests(TestCase):
    """Check annual standings, literal records and HTTP reads."""

    @staticmethod
    def test_preparation_preserves_one_standing_and_literal_events() -> None:
        """Carry standings forward and leave unknown dates unplaced."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            data = quality_history.read_directory(runtime)
            assert data is not None
            values = {
                row["year"]: tuple(
                    {
                        grade: count
                        for grade, count in row[side].items()
                        if count
                    }
                    for side in ("active", "withdrawn")
                )
                for row in data["annual"]
            }
            assert values == {
                2018: ({"Bplus": 1}, {}),
                2019: ({"Bplus": 1}, {}),
                2020: ({"FA": 2}, {"Bplus": 1}),
                2021: ({"FA": 2}, {"Bplus": 1}),
                2022: ({"FA": 1}, {"FA": 1, "Bplus": 1}),
                2023: ({"FA": 1, "A": 1}, {"FA": 1}),
                2024: ({"FA": 1, "A": 1, "GA": 1}, {"FL": 1}),
                2025: ({"FA": 1, "A": 1, "GA": 1}, {"FL": 1}),
                2026: ({"FA": 1, "A": 1, "GA": 1}, {"FL": 1}),
            }
            assert {
                row["year"]: {
                    grade: count
                    for grade, count in row["recognitions"].items()
                    if count
                }
                for row in data["annual"]
            } == {
                2018: {"Bplus": 1},
                2019: {},
                2020: {"FA": 2},
                2021: {},
                2022: {},
                2023: {"A": 1},
                2024: {"GA": 1},
                2025: {},
                2026: {},
            }
            assert data["events"][0]["date"] == "2026-04-01"
            assert data["events"][-2]["date"] == "1999-01-01"
            assert data["events"][-1] == {
                "page_id": 2,
                "title": "Still_featured",
                "revision_id": 102,
                "action": "removed",
                "grade": "FL",
                "date": None,
            }
            assert {row["page_id"] for row in data["events"]} == {
                1,
                2,
                3,
                4,
                6,
            }

    @staticmethod
    def test_quarters_match_annual_counts_and_partial_observation() -> None:
        """Carry grades through the latest UTC observation."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            data = quality_history.read_directory(runtime)
            assert data is not None
            series = data["quarterly"]
            assert [row["date"] for row in series] == [
                f"{year}-{suffix}"
                for year in range(2018, 2026)
                for suffix in ("03-31", "06-30", "09-30", "12-31")
            ] + ["2026-03-01"]
            assert [row["active"] for row in series[3::4]] == [
                row["active"] for row in data["annual"][:-1]
            ]
            assert series[-1]["active"] == data["annual"][-1]["active"]
            featured = [row["active"]["FA"] for row in series[8:12]]
            assert featured == [1, 1, 2, 2]
            assert all(row["active"]["GA"] == 1 for row in series[-5:])

    @staticmethod
    def test_quarters_keep_temporary_grades_and_page_cutoffs() -> None:
        """Track promotions and withdrawals that vanish by year end."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            events = [
                _snapshot(
                    10,
                    110,
                    "Promoted_then_withdrawn",
                    _event("GA", "added", "2026-04-01"),
                    _event("FA", "added", "2026-07-01"),
                    _event("GA", "removed", "2026-08-01"),
                    _event("FA", "removed", "2026-10-01"),
                    _event("FL", "added", "2026-12-01"),
                ),
                _snapshot(
                    11,
                    111,
                    "Remains_listed",
                    _event("FL", "added", "2026-06-30"),
                    _event("GA", "removed", "2026-09-30"),
                ),
            ]
            for row in events:
                row["observed_at"] = _DIRECTORY_OBSERVED
            events.append({
                **_snapshot(12, 112, "Latest_empty_snapshot"),
                "observed_at": _OBSERVED.replace(month=12, day=31),
            })
            history_store.merge_save(
                runtime / ENGLISH_HISTORY_PATH,
                pl.DataFrame(events, schema=history_store.SCHEMA),
            )
            quality_history.prepare_directory(runtime, wiki="enwiki")
            data = quality_history.read_directory(runtime, wiki="enwiki")
            assert data is not None
            assert data["events"][0]["date"] == "2026-12-01"
            assert data["quarterly"] == [
                {"date": "2026-03-31", "active": {"FA": 0, "FL": 0, "GA": 0}},
                {"date": "2026-06-30", "active": {"FA": 0, "FL": 1, "GA": 1}},
                {"date": "2026-09-30", "active": {"FA": 1, "FL": 1, "GA": 0}},
                {"date": "2026-12-31", "active": {"FA": 0, "FL": 1, "GA": 0}},
            ]
            assert data["annual"] == [
                {
                    "year": 2026,
                    "active": {"FA": 0, "FL": 1, "GA": 0},
                    "withdrawn": {"FA": 1, "FL": 0, "GA": 0},
                    "recognitions": {"FA": 0, "FL": 1, "GA": 0},
                }
            ]
            page = TestClient(create_app(runtime)).get(ENGLISH_ROUTE)
            assert page.status_code == HTTPStatus.OK
            assert '<time datetime="2026-12-01">1 Dec 2026</time>' in page.text
            chart = page.text.split('data-quality-history-chart=""', 1)[1]
            trend = chart.split("</svg>", 1)[0]
            assert set(
                re.findall(r'<g data-history-grade="(\w+)"', trend)
            ) == {
                "FA",
                "FL",
                "GA",
            }
            assert re.findall(
                r'<circle\b[^>]*data-history-grade="(\w+)"', trend
            ) == ["FL"]

    @staticmethod
    def test_unplaced_events_leave_both_series_empty() -> None:
        """Keep unusable dates only in the event records."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            page = _snapshot(
                10,
                110,
                "Unplaced",
                _event("FA", "added", None),
                _event("GA", "added", "2000-12-31"),
                _event("FL", "added", "2026-03-02"),
            )
            history_store.merge_save(
                runtime / HISTORY_PATH,
                pl.DataFrame([page], schema=history_store.SCHEMA),
            )
            quality_history.prepare_directory(runtime)
            data = quality_history.read_directory(runtime)
            assert data is not None
            assert data["annual"] == data["quarterly"] == []
            assert [event["date"] for event in data["events"]] == [
                "2026-03-02",
                "2000-12-31",
                None,
            ]

    def test_preparation_refreshes_a_legacy_directory(self) -> None:
        """Read older annual charts until the next preparation."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            current = quality_history.read_directory(runtime)
            assert current is not None
            for schema, recognitions in ((2, False), (3, True)):
                with self.subTest(schema=schema):
                    data = quality_history.read_directory(runtime)
                    assert data is not None
                    del data["quarterly"]
                    if not recognitions:
                        for row in data["annual"]:
                            del row["recognitions"]
                    write_values(
                        runtime / quality_history.DIRECTORY_PATH,
                        {**data, "schema": schema},
                    )
                    client = TestClient(create_app(runtime))
                    before = client.get("/quality-history/?lang=en").text
                    assert 'data-quality-history-chart=""' in before
                    assert (
                        'data-quality-recognition-chart=""' in before
                    ) is recognitions
                    quality_history.prepare_directory(runtime)
                    assert quality_history.read_directory(runtime) == current
                    after = client.get("/quality-history/?lang=en").text
                    assert 'data-quality-recognition-chart=""' in after

    def test_reject_incomplete_or_inconsistent_quarters(self) -> None:
        """Reject gaps, invalid counts and annual mismatches."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            data = quality_history.read_directory(runtime)
            assert data is not None
            series = data["quarterly"]
            first = series[0]["active"]
            path = runtime / quality_history.DIRECTORY_PATH
            for index, change in (
                (0, {"date": "2018-03-30"}),
                (0, {"active": {"FA": 1}}),
                (0, {"active": {**first, "Bplus": True}}),
                (0, {"active": {**first, "Bplus": -1}}),
                (0, {"active": {**first, "Bplus": 2}}),
                (3, {"active": {**first, "Bplus": 0}}),
                (-1, {"active": first}),
                (-1, {"date": "2026-02-30"}),
            ):
                with self.subTest(index=index, change=change):
                    altered = series.copy()
                    altered[index] = {**series[index], **change}
                    write_values(path, {**data, "quarterly": altered})
                    with self.assertRaises(ValueError):
                        quality_history.read_directory(runtime)
            write_values(path, {**data, "quarterly": series[1:]})
            with self.assertRaises(ValueError):
                quality_history.read_directory(runtime)
            quality_history.prepare_directory(runtime)
            assert quality_history.read_directory(runtime) == data

    def test_rejected_source_preserves_directory(self) -> None:
        """Keep the prior directory when the source cannot be read."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            path = runtime / quality_history.DIRECTORY_PATH
            contents = path.read_bytes()
            (runtime / HISTORY_PATH).write_bytes(b"damaged source")
            with self.assertRaises(ValueError):
                quality_history.prepare_directory(runtime)
            assert path.read_bytes() == contents

    def test_damaged_projection_is_unavailable(self) -> None:
        """Check saved rows before the page renders them."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            data = quality_history.read_directory(runtime)
            assert data is not None
            data["events"][0]["date"] = "2026-04-31"
            write_values(runtime / quality_history.DIRECTORY_PATH, dict(data))
            with self.assertRaises(ValueError):
                quality_history.read_directory(runtime)
            response = TestClient(create_app(runtime)).get(
                "/quality-history/?lang=en"
            )
            assert response.status_code == HTTPStatus.OK
            assert 'id="quality-history-events"' not in response.text

    @staticmethod
    def test_native_page_filters_without_source_reads() -> None:
        """Show all events by default and link saved talk revisions."""
        with (
            TemporaryDirectory() as directory,
            patch.object(
                history_store, "load", wraps=history_store.load
            ) as load,
        ):
            runtime = Path(directory)
            _prepare(runtime)
            load.reset_mock()
            client = TestClient(create_app(runtime))
            response = client.get("/quality-history/?lang=en")
            assert response.status_code == HTTPStatus.OK
            assert 'data-quality-history-chart=""' in response.text
            assert 'data-quality-recognition-chart=""' in response.text
            assert re.search(
                r'<polyline\b[^>]* class="quality-history-line"', response.text
            )
            assert "quality-history-line-edge" not in response.text
            assert 'data-history-standing="withdrawn"' not in response.text
            assert ">Notes</th>" in response.text
            assert re.findall(
                r'type="checkbox" name="grade" value="([^"]+)">',
                response.text,
            ) == ["FA", "FL", "A", "AL", "GA", "Bplus"]
            assert re.findall(
                r'type="checkbox" name="view" value="([^"]+)">',
                response.text,
            ) == ["added", "removed"]
            assert 'type="date" name="date_from" value=""' in response.text
            assert 'type="date" name="date_to" value=""' in response.text
            assert ">Recognitions</a></td>" in response.text
            assert ">Withdrawals</a></td>" in response.text
            assert (
                "data-paged-search-reset hidden>Clear filters" in response.text
            )

            withdrawn = client.get("/quality-history/?lang=en&view=removed")
            assert withdrawn.status_code == HTTPStatus.OK
            assert "Date unknown" in withdrawn.text
            assert "Special%3APermanentLink%2F101" in withdrawn.text
            assert ">Recognitions</a></td>" not in withdrawn.text
            assert (
                'href="/quality-history/?lang=en#quality-history-events" '
                "data-paged-search-reset>Clear filters</a>"
            ) in withdrawn.text

            filtered = client.get(
                "/quality-history/?lang=en&article=1&view=added&grade=GA&year=2024"
            )
            assert filtered.status_code == HTTPStatus.OK
            assert "Reinstated article" in filtered.text
            assert ">Recognitions</a></td>" in filtered.text
            assert "Still featured" not in filtered.text
            assert "Special%3APermanentLink%2F101" in filtered.text
            assert "Promoted from" not in filtered.text
            assert (
                'type="date" name="date_from" value="2024-01-01"'
                in filtered.text
            )
            assert (
                'type="date" name="date_to" value="2024-12-31"'
                in filtered.text
            )
            legacy = client.get(
                "/quality-history/?lang=en&grade=A&view=all&year="
            )
            assert legacy.status_code == HTTPStatus.OK
            assert 'name="grade" value="A" checked' in legacy.text
            assert 'datetime="2023-05-13"' in legacy.text
            for invalid in (
                "view=removed&view=all",
                "view=added&view=added",
                "grade=List",
                "grade=FA&grade=FA",
                "grade=&grade=GA",
                "date_from=2024-02-30",
                "date_from=2024-03-01&date_to=2024-02-29",
                "date_to=2024-02-29&date_to=2024-03-01",
                "year=2024&date_from=2024-02-29",
                "sort=title",
                "size=11",
            ):
                assert (
                    client.get(f"/quality-history/?{invalid}").status_code
                    == HTTPStatus.BAD_REQUEST
                )
            assert (
                client.post("/quality-history/").status_code
                == HTTPStatus.METHOD_NOT_ALLOWED
            )
            load.assert_not_called()

    @staticmethod
    def test_search_checks_choices_and_includes_range_endpoints() -> None:
        """Match multiple choices and date bounds."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            client = TestClient(create_app(runtime))
            url = "/quality-history/?lang=en"
            response = client.get(
                url + "&grade=FA&grade=FL&view=added&view=removed"
                "&date_from=2020-08-10&date_to=2024-02-13"
            )
            assert response.status_code == HTTPStatus.OK
            assert re.findall(r'<time datetime="([\d-]+)"', response.text) == [
                "2024-02-13",
                "2024-02-13",
                "2022-02-16",
                "2020-08-10",
            ]
            for name, value in (
                ("grade", "FA"),
                ("grade", "FL"),
                ("view", "added"),
                ("view", "removed"),
            ):
                assert (
                    f'name="{name}" value="{value}" checked' in response.text
                )
            assert "Date unknown" not in response.text
            assert ">Recognitions</a></td>" in response.text
            assert ">Withdrawals</a></td>" in response.text

            start = client.get(url + "&date_from=2026-04-01&date_to=")
            assert start.status_code == HTTPStatus.OK
            assert re.findall(r'<time datetime="([\d-]+)"', start.text) == [
                "2026-04-01",
                "2026-04-01",
            ]
            end = client.get(url + "&date_from=&date_to=2020-02-01")
            assert end.status_code == HTTPStatus.OK
            assert re.findall(r'<time datetime="([\d-]+)"', end.text) == [
                "2020-02-01",
                "2020-02-01",
                "2018-01-07",
                "1999-01-01",
            ]

    @staticmethod
    def test_navigation_keeps_all_checked_values_and_dates() -> None:
        """Keep repeated fields on paging, sort and language links."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            client = TestClient(create_app(runtime))
            url = (
                "/quality-history/?lang=en&size=10&sort=date&order=asc"
                "&grade=FA&grade=FL&grade=A&grade=AL&grade=GA&grade=Bplus"
                "&view=added&view=removed&date_from=1999-01-01&date_to=2026-04-01"
            )
            response = client.get(url)
            assert response.status_code == HTTPStatus.OK
            links = [
                parse_qs(urlsplit(unescape(href)).query)
                for href in re.findall(
                    r'<a\b[^>]* href="([^"]+)"', response.text
                )
            ]
            keys = ("grade", "view", "date_from", "date_to")
            expected = parse_qs(urlsplit(url).query)
            for name, value in (
                ("page", "2"),
                ("sort", "article"),
                ("lang", "zh-hans"),
            ):
                assert any(
                    query.get(name) == [value]
                    and all(query.get(key) == expected[key] for key in keys)
                    for query in links
                )
            second = client.get(url + "&page=2")
            assert second.status_code == HTTPStatus.OK
            assert 'datetime="2026-04-01"' in second.text

    @staticmethod
    def test_promotion_notes_use_the_full_dated_history() -> None:
        """Describe earlier grades even when a filter hides them."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            history_store.merge_save(
                runtime / HISTORY_PATH,
                pl.DataFrame(
                    [
                        _snapshot(
                            7,
                            108,
                            "Promoted_list",
                            _event("GA", "added", "2024-01-07"),
                            _event("GA", "removed", "2025-08-10"),
                            _event("FL", "added", "2025-08-10"),
                        ),
                        _snapshot(
                            8,
                            109,
                            "Same_day_list",
                            _event("GA", "added", "2025-08-10"),
                            _event("FL", "added", "2025-08-10"),
                        ),
                        _snapshot(
                            9,
                            110,
                            "Former_good_article",
                            _event("GA", "added", "2024-01-07"),
                            _event("GA", "removed", "2025-08-09"),
                            _event("FL", "added", "2025-08-10"),
                        ),
                        _snapshot(
                            10,
                            111,
                            "Promoted_article",
                            _event("Bplus", "added", "2023-09-09"),
                            _event("GA", "added", "2024-01-07"),
                            _event("A", "added", "2025-08-10"),
                        ),
                    ],
                    schema=history_store.SCHEMA,
                ),
            )
            quality_history.prepare_directory(runtime)
            client = TestClient(create_app(runtime))
            page = client.get(
                "/quality-history/?lang=zh-hant&grade=FL&year=2025"
            )
            assert page.status_code == HTTPStatus.OK
            assert ">備註</th>" in page.text
            assert page.text.count("<td>從優良條目升格</td>") == 1
            article = client.get(
                "/quality-history/?lang=en&article=10&view=added"
            )
            assert article.status_code == HTTPStatus.OK
            assert (
                "<td>Promoted from B+ class article status</td>"
                in article.text
            )
            assert "<td>Promoted from good article status</td>" in article.text

    @staticmethod
    def test_sort_applies_before_pagination() -> None:
        """Sort all events and keep unknown dates at the end."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            client = TestClient(create_app(runtime))
            url = (
                "/quality-history/?lang=en&view=all&size=10"
                "&sort=date&order=asc"
            )
            first = client.get(url).text
            second = client.get(url + "&page=2").text
            assert 'rel="next"' in first
            assert 'scope="col" aria-sort="ascending"' in first
            assert 'datetime="1999-01-01"' in first
            assert 'datetime="2026-04-01"' not in first
            assert 'datetime="2026-04-01"' in second
            indexes = r'<th scope="row" class="row-number">(\d+)</th>'
            assert re.findall(
                indexes, _section(first, "quality-history-events")
            ) == list(map(str, range(1, 11)))
            assert (
                re.search(indexes, _section(second, "quality-history-events"))[
                    1
                ]
                == "11"
            )
            assert second.index('datetime="2026-04-01"') < second.index(
                "Date unknown"
            )

            narrowed = client.get(url + "&grade=GA&year=2026&article=2&page=1")
            assert narrowed.status_code == HTTPStatus.OK
            assert 'datetime="2026-04-01"' in narrowed.text
            assert 'datetime="2020-02-01"' not in narrowed.text
            assert re.findall(
                indexes, _section(narrowed.text, "quality-history-events")
            ) == ["1"]


class QualityHistoryDirectoryTests(TestCase):
    """Check current membership and filters through the native route."""

    @staticmethod
    def test_overview_counts_the_whole_current_directory() -> None:
        """Keep grade totals independent of events and list filters."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            save_quality_history_members(runtime)
            client = TestClient(create_app(runtime))
            expected = [
                ("高品质条目总数", "13"),
                ("典范条目", "1"),
                ("特色列表", "1"),
                ("甲级条目", "10"),
                ("甲级列表", "0"),
                ("优良条目", "1"),
                ("乙上级条目", "0"),
            ]
            for query in ("", "&article_page=2", "&article_grade=AL"):
                page = client.get(f"{_ZH_ROUTE}?lang=zh-hans{query}")
                assert page.status_code == HTTPStatus.OK
                overview = _section(page.text, "quality-history-overview")
                assert "暂时无法显示历年图表和事件记录。" in overview
                assert (
                    re.findall(r"<dt>([^<]+)</dt>\s*<dd>(\d+)</dd>", overview)
                    == expected
                )

    @staticmethod
    def test_empty_directory_counts_zero_for_every_grade() -> None:
        """Keep a known empty directory distinct from missing data."""
        with (
            TemporaryDirectory() as directory,
            patch.object(
                quality_history_directory, "read_articles", return_value=[]
            ),
        ):
            response = TestClient(create_app(Path(directory))).get(
                f"{ENGLISH_ROUTE}?lang=en"
            )
            assert response.status_code == HTTPStatus.OK
            overview = _section(response.text, "quality-history-overview")
            assert re.findall(r"<dd>(\d+)</dd>", overview) == ["0"] * 4
            articles = _section(response.text, _ARTICLE_ANCHOR)
            assert 'class="quality-history-article-empty"' in articles
            assert 'data-column-settings="history-articles-en"' in articles

    @staticmethod
    def test_chinese_annotations_use_the_cohort_sql_clock() -> None:
        """Retain matching task forces and ignore newer alert tags."""
        later = _DIRECTORY_OBSERVED + dt.timedelta(minutes=15)
        groups = pl.DataFrame({
            "page_id": [_POKEMON_PAGE],
            "taskforces": [["电子游戏/宝可梦工作组"]],
        })
        alert = {
            "observed_at": later.isoformat(),
            "data": {
                "items": [{"page_id": _POKEMON_PAGE, "kind": "notability"}]
            },
        }
        with (
            TemporaryDirectory() as directory,
            patch.object(
                quality_history_directory,
                "read_report_cache",
                return_value=alert,
            ),
            patch(
                "data.project_base.project_members",
                side_effect=[
                    (later, groups.clear()),
                    (_DIRECTORY_OBSERVED, groups),
                ],
            ),
        ):
            runtime = Path(directory)
            save_quality_history_members(runtime)
            articles = quality_history_directory.read_articles(
                runtime, wiki="zhwiki", today=later.date()
            )
            assert articles is not None
            pokemon = next(
                row for row in articles if row["page_id"] == _POKEMON_PAGE
            )
            assert pokemon["workgroups"] == ["pokemon"]
            assert "notability" not in pokemon["notes"]
            assert "needs-screenshot" in pokemon["notes"]

    @staticmethod
    def test_chinese_title_modes_and_combined_filters() -> None:
        """Combine title modes, assessment, milestone and group."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            save_quality_history_members(runtime)
            client = TestClient(create_app(runtime))

            def selected(**filters: object) -> str:
                query = urlencode({"lang": "en", **filters}, doseq=True)
                response = client.get(f"{_ZH_ROUTE}?{query}")
                assert response.status_code == HTTPStatus.OK
                return _section(response.text, _ARTICLE_ANCHOR)

            titles = ["寶可夢 Arcade", "宝可梦 arcade 续集"]
            assert _titles(selected(title="宝可梦")) == titles
            assert _titles(selected(title="Arcade")) == titles
            assert (
                _titles(selected(title="Arcade", case_sensitive="1"))
                == titles[:1]
            )
            assert (
                _titles(selected(title="宝可梦", script_sensitive="1"))
                == titles[1:]
            )
            assert (
                _titles(selected(title=r"^寶可夢 Arcade$", regex="1"))
                == titles[:1]
            )

            both = selected(
                article_grade=["FA", "GA"],
                workgroup=["pokemon", "square-enix"],
            )
            assert _titles(both) == titles
            assert 'name="workgroup" value="pokemon" checked' in both
            assert 'name="workgroup" value="square-enix" checked' in both
            narrowed = selected(
                title="Arcade",
                article_grade=["FA", "GA"],
                workgroup="pokemon",
                listed_from="2026-09-04",
                listed_to="2026-09-04",
            )
            assert _titles(narrowed) == titles[:1]
            assert '<time datetime="2026-09-04">4 Sep 2026</time>' in narrowed
            assert "zh.wikipedia.org/wiki/寶可夢_Arcade" in unquote(narrowed)
            for tag in ("vital", "needs-screenshot"):
                assert (
                    Interface("en").text(f"quality_history.tag.{tag}")
                    in narrowed
                )
            assert (
                _titles(selected(article_grade="FL", listed_to="2026-12-31"))
                == []
            )
            excluded = selected(title="普通級別")
            assert _titles(excluded) == []
            assert 'class="quality-history-article-empty"' in excluded
            invalid_regex = selected(title="[", regex="1")
            assert _titles(invalid_regex) == []
            assert 'aria-invalid="true"' in invalid_regex
            assert (
                'aria-describedby="quality-history-title-error"'
                in invalid_regex
            )
            assert 'id="quality-history-title-error"' in invalid_regex

    @staticmethod
    def test_missing_directory_keeps_available_history() -> None:
        """Distinguish absent article data from zero matches."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            response = TestClient(create_app(runtime)).get(_ZH_ROUTE)
            assert response.status_code == HTTPStatus.OK
            assert "quality-history-summary" not in response.text
            articles = _section(response.text, _ARTICLE_ANCHOR)
            assert 'class="quality-history-article-unavailable"' in articles
            assert 'class="quality-history-article-empty"' not in articles
            assert "<form " not in articles
            assert "data-column-settings" not in articles
            assert 'id="quality-history-events"' in response.text
            assert 'data-column-settings="history-events"' in response.text

    @staticmethod
    def test_directory_controls_preserve_the_event_selection() -> None:
        """Retain both selections when paging or switching languages."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            save_quality_history_members(runtime)
            client = TestClient(create_app(runtime))
            query = "lang=en&title=Archive&grade=FA&view=added"
            query += "&date_from=2020-01-01"
            response = client.get(f"{_ZH_ROUTE}?{query}")
            assert response.status_code == HTTPStatus.OK
            content = response.text
            assert (
                content.index('id="quality-history-overview"')
                < content.index('id="quality-history-recognitions"')
                < content.index('id="quality-history-annual"')
                < content.index(f'id="{_ARTICLE_ANCHOR}"')
                < content.index('id="quality-history-events"')
            )
            articles = _section(content, _ARTICLE_ANCHOR)
            events = _section(content, "quality-history-events")
            for section in (articles, events):
                assert (
                    section.index(
                        "</fieldset>", section.index("data-history-date-error")
                    )
                    < section.index("data-paged-search-error")
                    < section.index('class="form-actions"')
                )
            assert 'type="hidden" name="grade" value="FA"' in articles
            assert (
                'type="hidden" name="date_from" value="2020-01-01"' in articles
            )
            assert 'type="hidden" name="title" value="Archive"' in events
            assert "Reinstated article" in events
            assert "Still featured" in events
            language_link = re.search(
                r'<a href="([^"]+)" lang="zh-Hant"', content
            )
            assert language_link is not None
            language_query = parse_qs(
                urlsplit(unescape(language_link[1])).query
            )
            assert language_query["title"] == ["Archive"]
            assert language_query["grade"] == ["FA"]

            first = client.get(
                f"{_ZH_ROUTE}?lang=en&view=removed&article_size=10"
            ).text
            first_articles = _section(first, _ARTICLE_ANCHOR)
            next_page = re.search(
                r'<a\b[^>]*rel="next"[^>]*href="([^"]+)"', first_articles
            )
            assert next_page is not None
            next_url = urlsplit(unescape(next_page[1]))
            assert next_url.fragment == _ARTICLE_ANCHOR
            next_query = parse_qs(next_url.query)
            assert next_query["article_page"] == ["2"]
            assert next_query["view"] == ["removed"]
            second = client.get(next_url.path + "?" + next_url.query)
            assert second.status_code == HTTPStatus.OK
            assert "終夜列表" in _titles(
                _section(second.text, _ARTICLE_ANCHOR)
            )
            assert "Withdrawals" in _section(
                second.text, "quality-history-events"
            )

            for invalid in (
                "title=one&title=two",
                "case_sensitive=true",
                "article_grade=B",
                "listed_from=2026-09-31",
                "listed_from=2026-09-04&listed_to=2026-09-03",
                "workgroup=unknown",
                "article_size=11",
            ):
                assert (
                    client.get(f"{_ZH_ROUTE}?{invalid}").status_code
                    == HTTPStatus.BAD_REQUEST
                )

    @staticmethod
    def test_english_directory_and_events_use_english_project_evidence() -> (
        None
    ):
        """Keep each wiki's sources distinct in the shared markup."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            save_quality_history_members(runtime)
            save_english_quality_history(runtime)
            client = TestClient(create_app(runtime))
            response = client.get(f"{ENGLISH_ROUTE}?lang=en&render=vue")
            assert response.status_code == HTTPStatus.OK
            assert response.headers["content-type"].startswith("text/html")
            content = response.text
            assert 'data-quality-recognition-chart=""' in content
            assert 'data-quality-history-chart=""' in content
            articles = _section(content, _ARTICLE_ANCHOR)
            assert _titles(articles) == [
                "Arcade Quest",
                "arcade Quest collection",
                "Quest spinoff",
            ]
            assert 'name="script_sensitive"' not in articles
            assert re.findall(
                r'name="article_grade" value="([A-Z]+)"', articles
            ) == ["FA", "FL", "GA"]
            rows = re.findall(r"<tr>(.*?)</tr>", articles, flags=re.DOTALL)[1:]
            assert "https://en.wikipedia.org/wiki/Arcade_Quest" in rows[0]
            assert '<th scope="row" lang="en">' in rows[0]
            chinese = rows[0].rsplit("<td>", 1)[1]
            assert 'role="img" aria-label="BL" title="BL"' in chinese
            assert 'fill="#B2FF66"' in chinese
            assert 'hreflang="zh" lang="zh" dir="auto"' in chinese
            assert "https://zh.wikipedia.org/wiki/街機冒險" in unquote(chinese)
            assert rows[1].rstrip().endswith("<td></td>")
            ungraded = rows[2].rsplit("<td>", 1)[1]
            assert ">冒險外傳</a>" in ungraded
            assert "analysis-swatch" not in ungraded
            assert "title=" not in ungraded
            assert 'datetime="2026-02-14"' in rows[0]
            assert 'datetime="2022-04-02"' in rows[1]
            assert "Date unknown" in rows[2]
            assert "Nintendo" in rows[0]
            assert (
                Interface("en").text("quality_history.tag.needs-photo")
                in rows[0]
            )

            events = _section(content, "quality-history-events")
            assert "Previously listed game" in events
            assert (
                "en.wikipedia.org/wiki/Special:PermanentLink/3205"
                in unquote(events)
            )
            assert "Promoted from good article status" in events
            assert "Reinstated article" not in events
            assert "Previously listed game" not in client.get(_ZH_ROUTE).text

    @staticmethod
    def test_chinese_counterpart_uses_current_saved_evidence() -> None:
        """Refresh the swatch only from eligible counterpart details."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            save_english_quality_history(runtime)
            client = TestClient(create_app(runtime))

            def counterpart() -> str:
                """Return the Chinese cell for the selected article."""
                response = client.get(
                    ENGLISH_ROUTE,
                    params={
                        "lang": "en",
                        "title": "^Arcade Quest$",
                        "regex": "1",
                    },
                )
                article = _section(response.text, _ARTICLE_ANCHOR)
                return article.rsplit("<td>", 1)[1].split("</td>")[0]

            assert 'aria-label="BL"' in counterpart()
            details = enwiki_directory.read(runtime, "details").filter(
                page_id=201
            )
            enwiki_directory.checkpoint(
                runtime,
                "details",
                details.with_columns(zh_class=pl.lit("Unrecognized")),
            )
            plain = counterpart()
            assert ">街機冒險</a>" in plain
            assert "analysis-swatch" not in plain
            assert "Unrecognized" not in plain
            future = _DIRECTORY_OBSERVED + dt.timedelta(days=1)
            enwiki_directory.checkpoint(
                runtime,
                "details",
                details.with_columns(scope_at=future, checked_at=future),
            )
            assert not counterpart().strip()

    @staticmethod
    def test_english_filters_and_localized_counterpart() -> None:
        """Combine exact title case and English workgroup evidence."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            save_english_quality_history(runtime)
            client = TestClient(create_app(runtime))
            filters = {
                "lang": "zh-hans",
                "title": "^Arcade Quest$",
                "regex": "1",
                "case_sensitive": "1",
                "article_grade": ["FA", "FL"],
                "listed_from": "2026-02-14",
                "listed_to": "2026-02-14",
                "workgroup": "nintendo",
            }
            response = client.get(
                f"{ENGLISH_ROUTE}?{urlencode(filters, doseq=True)}"
            )
            assert response.status_code == HTTPStatus.OK
            overview = _section(response.text, "quality-history-overview")
            assert re.findall(
                r"<dt>([^<]+)</dt>\s*<dd>(\d+)</dd>", overview
            ) == [
                ("高品质条目总数", "3"),
                ("典范条目", "1"),
                ("特色列表", "1"),
                ("优良条目", "1"),
            ]
            articles = _section(response.text, _ARTICLE_ANCHOR)
            assert _titles(articles) == ["Arcade Quest"]
            assert 'role="img" aria-label="乙表" title="乙表"' in articles
            assert ">街机冒险</a>" in articles
            assert "https://zh.wikipedia.org/wiki/街機冒險" in unquote(
                articles
            )
            for query in (
                "script_sensitive=1",
                "article_grade=A",
                "grade=Bplus",
            ):
                assert (
                    client.get(f"{ENGLISH_ROUTE}?{query}").status_code
                    == HTTPStatus.BAD_REQUEST
                )
