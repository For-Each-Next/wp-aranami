"""Verify saved observations, completed periods and shared SQL."""

# Exercise exact persisted contracts and historical identities.

import datetime as dt
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import project_data
from shared.config import PROJECT_DATA_TASKFORCES
from shared.project_base import select_members
from shared.support.activity import activity_observer
from shared.support.assessment_encoding import decode_assessments
from shared.support.parquet_tables import read_table
from tasks.project_data import capture

_NOW = dt.datetime(2026, 11, 14, tzinfo=dt.UTC)


class TestDataLayout(TestCase):
    """Preserve historical nulls and confirmed revisions."""

    @staticmethod
    def test_one_base_captures_parent_and_children() -> None:
        """Save Enum taskforces from a single captured project group."""
        columns = (
            "page_id",
            "page_namespace",
            "page_title",
            "page_revision",
            "page_rev_timestamp",
            "page_length",
            "page_is_redirect",
            "talk_page_id",
            "talk_revision",
            "pa_class",
            "pa_importance",
            "membership_project",
        )
        rows = [
            (
                1,
                0,
                "A",
                10,
                "20261113235900",
                100,
                0,
                2,
                20,
                "B",
                "Low",
                "电子游戏",
            ),
            (
                3,
                0,
                "B",
                30,
                "20261113235800",
                100,
                0,
                None,
                None,
                "C",
                None,
                "电子游戏",
            ),
            (
                1,
                0,
                "A",
                10,
                "20261113235900",
                100,
                0,
                2,
                20,
                "C",
                "High",
                "Games/A",
            ),
        ]
        with (
            TemporaryDirectory() as directory,
            activity_observer(Mock()),
            patch.dict(
                PROJECT_DATA_TASKFORCES,
                {("zhwiki", "电子游戏"): ("Games/A",)},
                clear=True,
            ),
            patch(
                "tasks.project_data.project_base.project_members",
                return_value=(
                    _NOW,
                    select_members(
                        pl.DataFrame(
                            rows, schema=columns, orient="row"
                        ).with_columns(
                            pl.col("page_rev_timestamp").str.to_datetime(
                                "%Y%m%d%H%M%S", time_zone="UTC"
                            )
                        ),
                        "zhwiki",
                        "电子游戏",
                    ),
                ),
            ) as fetch,
        ):
            root = Path(directory)
            bundle = capture(
                OfflineSite("zh", "wikipedia"),
                "电子游戏",
                _NOW.date(),
                runtime=root,
                observed_at=_NOW,
            )
            assert bundle.path == root / "data/archive/20261113.parquet"
            physical = pl.read_parquet(bundle.path)
            assert physical["pa_taskforces__length"].to_list() == [1, 0]
            with bundle.path.open("rb") as stream:
                logical, _ = read_table(bundle.path, stream)
            assert logical["pa_taskforces"].to_list() == [["Games/A"], []]
            assert isinstance(logical.schema["pa_taskforces"].inner, pl.Enum)
            assert physical.schema["page_is_redirect"] == pl.Boolean
            assert physical["page_rev_latest"].to_list() == [10, 30]
            assert physical["talk_page_latest"].to_list() == [20, None]
            assert physical["page_rev_timestamp"].item(
                0,
            ) == _NOW - dt.timedelta(minutes=1)
            child = project_data.read_snapshot(
                "zhwiki",
                "Games/A",
                _NOW.date(),
                runtime=root,
            )
            assert child is None
            fetch.assert_called_once()
            assert fetch.call_args.kwargs["daily"]

    @staticmethod
    def test_historical_read_preserves_unknown_talk_revision() -> None:
        """Read historical nulls without rewriting archived evidence."""
        source = pl.DataFrame({
            "page_id": [1],
            "page_namespace": [0],
            "page_title": ["A"],
            "rev_id": [10],
            "talk_page_rev": [20],
            "talk_page_id": [2],
            "page_is_redirect": [0],
            "page_length": [100],
            "pa_class": ["B"],
            "pa_importance": ["Low"],
        })
        with (
            TemporaryDirectory() as directory,
            patch.dict(PROJECT_DATA_TASKFORCES, {}, clear=True),
        ):
            root = Path(directory)
            current = project_data.ensure_snapshot(
                "zhwiki",
                "电子游戏",
                _NOW.date(),
                runtime=root,
                observed_at=_NOW,
                load_members=lambda _: source,
            )
            with current.path.open("rb") as stream:
                logical, _ = read_table(current.path, stream)
            encoded = (
                logical
                .drop(
                    "pa_taskforces",
                    "page_rev_timestamp",
                    "talk_page_latest",
                )
                .rename({"page_rev_latest": "rev_id"})
                .with_columns(
                    pl.lit([], dtype=pl.List(pl.String)).alias("taskforces"),
                )
            )
            manifest = dict(current.manifest)
            manifest["schema"] = 1
            manifest["metadata"]["source_contract"] = "project-membership-1"
            manifest["columns"] = {
                name: str(dtype) for name, dtype in encoded.schema.items()
            }
            manifest["sha256"] = hashlib.sha256(
                decode_assessments(encoded).write_json().encode(),
            ).hexdigest()
            encoded.write_parquet(
                current.path,
                metadata={"aranami": json.dumps(manifest)},
            )
            original = current.path.read_bytes()
            saved = project_data.read_snapshot(
                "zhwiki",
                "电子游戏",
                _NOW.date(),
                runtime=root,
            )
            assert saved is not None
            assert current.path.read_bytes() == original
            members = saved.tables["members"]
            assert members["talk_page_rev"].to_list() == [None]
            assert members["page_rev_timestamp"].to_list() == [None]
            assert members["talk_page_id"].to_list() == [2]
