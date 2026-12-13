"""Verify scoped annotation collection and atomic refreshes."""

# Keep verification on the standard-library test entrypoint.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import quality_history_annotations as store
from tasks.articles import quality_history_annotations as sources


def _members(grades: list[str]) -> pl.DataFrame:
    """Create tested members with a talk page and redirect.

    Returns:
        Membership rows in project-table format.
    """
    return pl.DataFrame({
        "page_id": [1, 2, 3, 4, 5],
        "talk_page_id": [11, 12, None, 14, 15],
        "page_namespace": [0, 0, 0, 1, 0],
        "page_is_redirect": [0, 0, 0, 0, 1],
        "pa_class": grades,
    })


def _tagged(
    page_id: int, observed_at: dt.datetime, tags: list[str]
) -> pl.DataFrame:
    """Create an annotation record.

    Returns:
        One recognized member and its observed tags.
    """
    return pl.DataFrame(
        [(page_id, observed_at, tags)], schema=store.SCHEMA, orient="row"
    )


class QualityHistoryAnnotationTests(TestCase):
    """Keep category observations scoped and independently refreshed."""

    def test_collector_projects_the_recognized_cohort(self) -> None:
        """Use each wiki's own classifications and category titles."""
        fixtures = (
            (
                "zhwiki",
                ["典范", "甲级列表", "乙", "优良", "乙上"],
                ("needs-cover", "talk", "cat", "需要辨识图像的电子游戏条目"),
            ),
            (
                "enwiki",
                ["FA", "GA", "B", "FL", "FA"],
                ("nintendo", "talk", "cat", "Nintendo task force articles"),
            ),
        )
        for wiki, grades, expected in fixtures:
            with self.subTest(wiki=wiki), TemporaryDirectory() as directory:
                site = Mock()
                site.dbName.return_value = wiki
                runtime = Path(directory)
                members = _members(grades)
                stamp = dt.datetime(2026, 12, 13, 4, 15, 8, tzinfo=dt.UTC)
                observed = pl.DataFrame({
                    "page_id": [11, 11, 13],
                    "name": [
                        expected[3].replace(" ", "_"),
                        "Unrelated",
                        expected[3].replace(" ", "_"),
                    ],
                })
                with (
                    patch.object(
                        sources.project_base,
                        "observed_table",
                        return_value=(stamp, observed),
                    ),
                    patch.object(store, "save", wraps=store.save) as save,
                ):
                    for _ in range(2):
                        sources.refresh(
                            site,
                            members,
                            runtime=runtime,
                            observed_at=stamp,
                            should_yield=lambda: False,
                        )
                save.assert_called_once()
                assert store.read(runtime, wiki)[
                    "observed_at"
                ].unique().to_list() == [stamp]
                assert store.read(runtime, wiki)["tags"].to_list() == [
                    [expected[0]],
                    [],
                ]

    @staticmethod
    def test_yield_preserves_the_previous_complete_observation() -> None:
        """Keep accepted data until all the new slices complete."""
        site = Mock()
        site.dbName.return_value = "enwiki"
        previous = _tagged(
            2, dt.datetime.now(dt.UTC) - dt.timedelta(hours=2), ["sega"]
        )
        members = _members(["FA", "GA", "Stub", "FA", "FA"])
        with (
            TemporaryDirectory() as directory,
            patch.object(
                sources.project_base,
                "observed_table",
                return_value=(
                    dt.datetime.now(dt.UTC),
                    pl.DataFrame({
                        "page_id": [11],
                        "name": ["All_Wikipedia_vital_articles"],
                    }),
                ),
            ) as query,
        ):
            runtime = Path(directory)
            store.save(runtime, "enwiki", previous)
            sources.refresh(
                site,
                members,
                runtime=runtime,
                should_yield=Mock(side_effect=[False, True]),
            )
            query.assert_called_once()
            assert store.read(runtime, "enwiki").equals(previous)

    def test_stale_or_invalid_annotations_cannot_replace_new_data(
        self,
    ) -> None:
        """Reject unsupported labels and keep a newer observation."""
        stamp = dt.datetime(2026, 12, 11, tzinfo=dt.UTC)
        latest = _tagged(11, stamp, ["needs-infobox"])
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            store.save(runtime, "zhwiki", latest)
            store.save(
                runtime,
                "zhwiki",
                _tagged(11, stamp - dt.timedelta(hours=1), []),
            )
            with self.assertRaisesRegex(
                ValueError, "Invalid quality history annotations"
            ):
                store.save(
                    runtime,
                    "zhwiki",
                    _tagged(11, stamp + dt.timedelta(hours=1), ["nintendo"]),
                )
            assert store.read(runtime, "zhwiki").equals(latest)
