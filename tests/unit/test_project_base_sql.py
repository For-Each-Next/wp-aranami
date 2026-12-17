"""Exercise Replica selections, timing and failed reads offline."""

# Inspect the actual driver boundary with a synthetic result cursor.
# ruff: file-ignore[private-member-access,pytest-unittest-raises-assertion]

import datetime as dt
from typing import override
from unittest import TestCase
from unittest.mock import MagicMock, Mock, PropertyMock, patch

import polars as pl
from sqlalchemy.dialects import mysql

from shared.project_base import TABLE_SCHEMAS, select_members
from shared.sources.quarry import Replica, project_base, query
from shared.sources.quarry.freshness import ReplicaBehindBoundaryError
from shared.support.activity import activity_observer

_FINISHED = dt.datetime(2026, 12, 1, 3, 15, 12, 345678, tzinfo=dt.UTC)
_DAY = _FINISHED.date()
_PROJECT = "电子游戏"
_CHILD = "电子游戏/我的世界"


def _row(name: str, /, **fields: object) -> tuple:
    keys = project_base._SLOTS[name]
    selected = {keys[field]: value for field, value in fields.items()}
    selected["dataset"] = name
    return tuple(selected.get(key) for key in project_base._WIRE_SCHEMA)


class TestProjectBaseSQL(TestCase):
    """Validate one statement and its result before durable storage."""

    @override
    def setUp(self) -> None:
        """Provide a fresh, bounded server-side cursor on each test."""
        engine = MagicMock()
        self.enterContext(
            patch.object(
                Replica,
                "engine",
                new_callable=PropertyMock,
                return_value=engine,
            )
        )
        self.connection = engine.connect.return_value.__enter__.return_value
        self.execute = self.connection.execution_options.return_value.execute
        self.result = self.execute.return_value
        self.result.keys.return_value = tuple(project_base._WIRE_SCHEMA)
        self.heartbeat = _row("heartbeat", last_updated="2026-12-01T00:00:00")

    def test_one_bound_statement_and_completion_before_projection(
        self,
    ) -> None:
        """Attach the last successful fetch time to every project."""
        history = Mock()
        clock = self.enterContext(patch.object(query, "dt"))
        clock.datetime.now.return_value = _FINISHED
        history.attach_mock(clock.datetime.now, "clock")
        history.attach_mock(self.result.fetchmany, "fetch")
        frame = self.enterContext(
            patch.object(query.pl, "DataFrame", wraps=pl.DataFrame)
        )
        history.attach_mock(frame, "materialize")
        self.enterContext(patch.object(query, "_FETCH_ROWS", 2))
        observer = Mock()
        self.enterContext(activity_observer(observer))
        self.result.fetchmany.side_effect = [
            [
                self.heartbeat,
                _row(
                    "members",
                    page_id=17,
                    page_revision=101,
                    page_rev_timestamp="20261130212500",
                    page_user="",
                    page_user_id=18,
                    talk_page_id=25,
                    talk_revision=204,
                    talk_deleted=4,
                    membership_project=_PROJECT,
                ),
            ],
            [_row("members", page_id=17, membership_project=_CHILD)],
        ]
        base = project_base.query_project_base(
            "zhwiki",
            (_PROJECT, _CHILD),
            _DAY,
            ids=(17,),
            daily=True,
            extra_categories=("Custom_lists",),
            extra_titles=("Not_here", "Game", "Game"),
        )
        self.connection.execution_options.assert_called_once_with(
            stream_results=True
        )
        self.execute.assert_called_once()
        compiled = self.execute.call_args.args[0].compile(
            dialect=mysql.dialect()
        )
        sql = str(compiled)
        assert "heartbeat_p.heartbeat" in sql
        assert "UNION ALL" in sql
        assert "JOIN revision AS discussion" in sql
        assert "JOIN actor AS talk_editor" in sql
        assert "JOIN page_props AS qid" in sql
        assert "change_tag_def" in sql
        assert "page.page_latest AS page_revision" in sql
        assert "talk.page_latest AS talk_revision" in sql
        assert [_PROJECT, _CHILD] in compiled.params.values()
        assert _PROJECT not in sql
        assert any(
            "Custom_lists" in value
            for value in compiled.params.values()
            if isinstance(value, list)
        )
        assert base.extra_categories == ("Custom_lists",)
        assert base.requested_titles["page_title"].to_list() == [
            "Game",
            "Not_here",
        ]
        assert [call[0] for call in history.mock_calls] == [
            "fetch",
            "materialize",
            "fetch",
            "clock",
            "materialize",
            "materialize",
        ]
        assert base.observed_at == _FINISHED
        for name, schema in TABLE_SCHEMAS.items():
            assert getattr(base, name).schema == pl.Schema(schema)
        members = select_members(base.members, "zhwiki", _PROJECT)
        assert members["taskforces"].to_list() == [[_CHILD]]
        assert members["page_rev_timestamp"].item() == dt.datetime(
            2026, 11, 30, 21, 25, tzinfo=dt.UTC
        )
        assert members["talk_deleted"].to_list() == [4]
        assert members["talk_user"].item() is None
        assert members["page_user"].item() is None
        assert members["page_user_id"].item() is None
        observer.assert_called_once()
        assert observer.call_args.args[1]["scope"] == {
            "projects": [_PROJECT, _CHILD]
        }

    def test_english_and_quarter_hour_branches(self) -> None:
        """Keep daily and wiki-specific branches out of other cycles."""
        self.result.fetchmany.return_value = [self.heartbeat]
        observer = Mock()
        with activity_observer(observer):
            result = project_base.query_project_base(
                "enwiki", ("Video games",), _DAY
            )
        assert result.categories.is_empty()
        assert result.discovery.is_empty()
        self.execute.assert_called_once()
        observer.assert_called_once()
        assert observer.call_args.args[1]["scope"] == {
            "projects": ["Video games"]
        }
        sql = str(
            self.execute.call_args.args[0].compile(dialect=mysql.dialect())
        )
        assert "change_tag_def" not in sql
        assert "JOIN page_props AS en_defaultsort" in sql
        assert "JOIN page_props AS en_displaytitle" in sql

    def test_quarter_capture_includes_custom_categories(self) -> None:
        """Reuse confirmed overrides in the shared Chinese capture."""
        self.result.fetchmany.return_value = [self.heartbeat]
        base = project_base.query_project_base(
            "zhwiki", (_PROJECT,), _DAY, extra_categories=("Custom_lists",)
        )
        compiled = self.execute.call_args.args[0].compile(
            dialect=mysql.dialect()
        )
        assert any(
            "Custom_lists" in value
            for value in compiled.params.values()
            if isinstance(value, list)
        )
        assert base.extra_categories == ("Custom_lists",)
        assert base.discovery.is_empty()

    def test_lag_and_incomplete_observations_fail_closed(self) -> None:
        """Keep prior results eligible on missing or stale inputs."""
        for lagging in (
            [],
            [_row("heartbeat", last_updated="2026-12-01T01:00:00+08:00")],
            [
                self.heartbeat,
                _row("heartbeat", last_updated="2026-11-30T23:59:59"),
            ],
        ):
            self.result.fetchmany.return_value = lagging
            with self.assertRaises(ReplicaBehindBoundaryError):
                project_base.query_project_base("zhwiki", (_PROJECT,), _DAY)
        self.result.fetchmany.return_value = [self.heartbeat] * 2
        with (
            patch.object(project_base, "MAX_BASE_ROWS", 1),
            self.assertRaisesRegex(ValueError, "row limit"),
        ):
            project_base.query_project_base("zhwiki", (_PROJECT,), _DAY)

    def test_activity_covers_requested_names(self) -> None:
        """Keep a null when no public edits are available."""
        self.result.fetchmany.return_value = [
            self.heartbeat,
            _row("activity", name="Editor", last_active="20261130170000"),
        ]
        result = project_base.query_project_base(
            "zhwiki",
            (_PROJECT,),
            _DAY,
            activity_names=("Missing", "Editor"),
        )
        self.execute.assert_called_once()
        assert "revision_userindex" in str(self.execute.call_args.args[0])
        assert result.activity.rows() == [
            ("Missing", None),
            ("Editor", dt.datetime(2026, 11, 30, 17, tzinfo=dt.UTC)),
        ]

    def test_stream_byte_budget(self) -> None:
        """Stop accumulating rows once the decoded byte cap is hit."""
        self.result.fetchmany.return_value = [self.heartbeat]
        with (
            patch.object(query, "_MAX_STREAM_BYTES", 1),
            self.assertRaisesRegex(ValueError, "byte limit"),
        ):
            project_base.query_project_base("zhwiki", (_PROJECT,), _DAY)

    def test_failed_fetch_records_no_completion(self) -> None:
        """Propagate partial read failures before taking a timestamp."""
        self.result.fetchmany.side_effect = [[self.heartbeat], OSError]
        with (
            patch.object(query, "_FETCH_ROWS", 1),
            patch.object(query, "dt") as clock,
            self.assertRaises(OSError),
        ):
            project_base.query_project_base("enwiki", ("Video games",), _DAY)
        clock.datetime.now.assert_not_called()
