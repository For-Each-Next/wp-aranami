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
from urllib.parse import parse_qs, urlsplit

import polars as pl
from starlette.testclient import TestClient

from data.articles import history_store, quality_history
from data.articles.storage import HISTORY_PATH
from data.prepared import write_values
from webservice.server import create_app

_OBSERVED = dt.datetime(2026, 3, 1, tzinfo=dt.UTC)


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
    def test_preparation_refreshes_a_legacy_directory() -> None:
        """Serve the old directory until preparation adds the chart."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            _prepare(runtime)
            data = quality_history.read_directory(runtime)
            assert data is not None
            for row in data["annual"]:
                del row["recognitions"]
            write_values(
                runtime / quality_history.DIRECTORY_PATH, {**data, "schema": 2}
            )
            client = TestClient(create_app(runtime))
            before = client.get("/quality-history/?lang=en").text
            assert 'data-quality-history-chart=""' in before
            assert 'data-quality-recognition-chart=""' not in before

            quality_history.prepare_directory(runtime)
            after = client.get("/quality-history/?lang=en").text
            assert 'data-quality-recognition-chart=""' in after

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
            assert second.index('datetime="2026-04-01"') < second.index(
                "Date unknown"
            )

            narrowed = client.get(url + "&grade=GA&year=2026&article=2&page=1")
            assert narrowed.status_code == HTTPStatus.OK
            assert 'datetime="2026-04-01"' in narrowed.text
            assert 'datetime="2020-02-01"' not in narrowed.text
