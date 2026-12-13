"""Verify monthly discovery and responsible event ordering."""

from __future__ import annotations

import datetime as dt
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from discovery_fixtures import discovery_rows
from wiki_fixtures import OfflineSite

from data.new_pages import DailyRecord
from shared.support.regions import managed_region
from tasks.zhwiki import new_pages

_SITE = OfflineSite("zh", "wikipedia")


class TestNewPageEvents(TestCase):
    """Retain required dates and order by responsible revisions."""

    def test_calendar_month_backfills_oldest_first(self) -> None:
        """Cover October 8 to November 7 and clamp short months."""
        for stop, start in (
            (dt.date(2026, 11, 8), dt.date(2026, 10, 8)),
            (dt.date(2026, 3, 31), dt.date(2026, 2, 28)),
            (dt.date(2028, 3, 31), dt.date(2028, 2, 29)),
            (dt.date(2026, 1, 8), dt.date(2025, 12, 8)),
        ):
            with (
                self.subTest(stop=stop),
                patch.object(
                    new_pages,
                    "collect_day",
                    side_effect=lambda _, day, **_kwargs: DailyRecord(
                        day,
                        discovery_count=0,
                    ),
                ) as collect,
                patch.object(
                    new_pages,
                    "query_pages_by_wikiproject",
                    return_value=pl.DataFrame(
                        schema={
                            "page_id": pl.Int64,
                            "full_title": pl.String,
                            "pa_class": pl.String,
                        },
                    ),
                ),
            ):
                prepared = new_pages.prepare_report(
                    managed_region("new-pages", ""),
                    _SITE,
                    stop,
                    project="电子游戏",
                )
            expected = tuple(
                start + dt.timedelta(days=offset)
                for offset in range((stop - start).days)
            )
            assert (
                tuple(call.args[1] for call in collect.call_args_list)
                == expected
            )
            assert prepared.dates == frozenset(expected)

    @staticmethod
    def test_namespace_groups_then_responsible_user_and_event_time() -> None:
        """Prioritize rewrites, then sort each group by actor."""
        day = dt.date(2026, 11, 1)
        rewritten = 4
        events = discovery_rows(
            day,
            (
                (
                    identifier,
                    namespace,
                    f"Game {identifier}",
                    identifier == rewritten,
                )
                for identifier, namespace in enumerate(
                    [10, 118, 0, 0, 0, 0], 1
                )
            ),
        ).with_columns(
            pl.Series("user_id", [1, 1, 20, 10, 10, None]),
            pl.Series(
                "occurred_at",
                [f"20261101{hour:02}0000" for hour in (0, 0, 0, 2, 1, 0)],
            ),
        )
        events = pl.concat([
            events,
            discovery_rows(day, [(4, 0, "Game 4", False)]),
        ])
        with (
            patch.object(new_pages.project_base, "table", return_value=events),
            patch.object(new_pages, "recover_discovery") as recovery,
            patch.object(
                new_pages,
                "read_revision_contents",
                return_value={
                    i * 10: Mock(
                        page_id=i,
                        revision_id=i * 10,
                        text="电子游戏",
                    )
                    for i in range(1, 7)
                },
            ) as bodies,
        ):
            record = new_pages.collect_day(_SITE, day, require_saved=True)
        assert [page.page_id for page in record.pages] == [5, 4, 3, 6, 2, 1]
        assert record.pages[1].converted
        recovery.assert_not_called()
        bodies.assert_called_once()
        assert list(bodies.call_args.kwargs["metadata"]) == [
            50,
            40,
            30,
            60,
            20,
            10,
        ]

    def test_missing_current_selection_does_not_launch_recovery(self) -> None:
        """Unavailable daily inputs leave publication due for retry."""
        day = dt.date(2026, 11, 1)
        with (
            patch.object(
                new_pages.project_base,
                "table",
                side_effect=FileNotFoundError,
            ),
            patch.object(
                new_pages,
                "recover_discovery",
                return_value=discovery_rows(day, []),
            ) as recovery,
        ):
            with self.assertRaises(FileNotFoundError):  # ruff: ignore[pytest-unittest-raises-assertion]
                new_pages.collect_day(_SITE, day, require_saved=True)
            recovery.assert_not_called()
            assert new_pages.collect_day(_SITE, day).discovery_count == 0
            recovery.assert_called_once_with("zhwiki", dt.date(2026, 11, 2))
