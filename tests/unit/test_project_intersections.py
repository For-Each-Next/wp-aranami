"""Verify project intersections and annual revision queries."""

import datetime as dt
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
)
from wiki_fixtures import OfflineSite

from shared.newsletter import DYK_PROJECT_DATABASE_TITLES
from shared.project_base import INTERSECTIONS_SCHEMA
from shared.sources.quarry import Replica, projects


class TestProjectIntersections(TestCase):
    """Keep scope filtering and overlapping memberships."""

    @staticmethod
    def test_empty_projects_skip_replica() -> None:
        """Keep empty input typed without a connection."""
        with patch("shared.sources.quarry.projects._replica") as replica:
            result = projects.query_project_intersections(
                OfflineSite("zh", "wikipedia"),
                "电子游戏",
                (),
            )
        replica.assert_not_called()
        assert result.is_empty()
        assert result.schema == {"page_id": pl.Int64, "project": pl.String}

    @staticmethod
    def test_intersection_branch_binds_names() -> None:
        """Bind exact names and omit unrelated metadata."""
        names = ("虚构角色", "传记", "公司", "音乐")
        statement = projects.intersection_rows("电子游戏", names)
        assert tuple(statement.selected_columns.keys()) == (
            "page_id",
            "project",
        )
        compiled = statement.compile()
        assert list(compiled.params.values()) == ["电子游戏", list(names)]
        assert all(name not in str(compiled) for name in (*names, "电子游戏"))
        assert "page_title" not in str(compiled)
        assert "talk" not in str(compiled)

    @staticmethod
    def test_sql_filters_scope_and_retains_overlapping_memberships() -> None:
        """Retain overlaps and exclude unrelated pages."""
        metadata = MetaData()
        project = Table(
            "page_assessments_projects",
            metadata,
            Column("pap_project_id", Integer, primary_key=True),
            Column("pap_project_title", String),
        )
        assessment = Table(
            "page_assessments",
            metadata,
            Column("pa_page_id", Integer, primary_key=True),
            Column("pa_project_id", Integer, primary_key=True),
        )
        engine = create_engine("sqlite://")
        replica = Replica("zhwiki")
        replica._engine = engine  # ruff: ignore[private-member-access]
        try:
            with engine.begin() as connection:
                metadata.create_all(connection)
                connection.execute(
                    project.insert(),
                    [
                        {
                            "pap_project_id": number,
                            "pap_project_title": title,
                        }
                        for number, title in enumerate(
                            (
                                "电子游戏",
                                "虚构角色",
                                "传记",
                                "公司",
                                "音樂",
                                "其他",
                                "音乐",
                                "音樂/流行音樂",
                            ),
                        )
                    ],
                )
                connection.execute(
                    assessment.insert(),
                    [
                        {"pa_page_id": page_id, "pa_project_id": project_id}
                        for page_id, project_id in (
                            (1, 0),
                            (1, 1),
                            (1, 2),
                            (1, 3),
                            (1, 4),
                            (2, 0),
                            (2, 3),
                            (2, 5),
                            (3, 1),
                            (3, 4),
                            (4, 0),
                            (4, 5),
                            (1, 6),
                            (2, 6),
                            (3, 6),
                            (4, 7),
                        )
                    ],
                )
            statement = projects.intersection_rows(
                "电子游戏",
                ("虚构角色", "传记", "公司", "音乐"),
            ).order_by("page_id", "project")
            result = replica.query(
                statement, schema_overrides=INTERSECTIONS_SCHEMA
            ).collect()
            assert result.rows() == [
                (1, "传记"),
                (1, "公司"),
                (1, "虚构角色"),
                (1, "音乐"),
                (2, "公司"),
                (2, "音乐"),
            ]
            assert result.schema == {"page_id": pl.Int64, "project": pl.String}
            exact = replica.query(
                projects.intersection_rows(
                    "电子游戏", tuple(DYK_PROJECT_DATABASE_TITLES)
                ),
                schema_overrides=INTERSECTIONS_SCHEMA,
            ).collect()
            # Explicit aliases include traditional rows only.
            assert exact.filter(pl.col("project") == "音樂").rows() == [
                (1, "音樂"),
            ]
            assert not exact.filter(
                pl.col("project") == "音樂/流行音樂",
            ).height
        finally:
            engine.dispose()


class TestProjectRevisionCounts(TestCase):
    """Verify annual revision queries stay bounded and read-only."""

    @staticmethod
    def test_history_filters_exact_owners_and_utc_boundaries() -> None:
        """Reuse the saved cohort and inspect only the missing heads."""
        with patch(
            "shared.sources.quarry.query._fetch",
            return_value=(("page_id", "head", "revisions"), []),
        ) as fetch:
            result = projects.historical_revision_counts(
                OfflineSite("zh", "wikipedia"),
                [17, 29, 17],
                dt.date(2026, 1, 1),
                dt.date(2027, 1, 1),
            )
        fetch.assert_called_once()
        _, statement, _ = fetch.call_args.args
        compiled = statement.compile()
        assert compiled.params == {
            "rev_id_1": [17, 29],
            "rev_timestamp_1": "20260101000000",
            "rev_timestamp_2": "20270101000000",
        }
        sql = str(compiled)
        assert "page_assessments" not in sql
        assert "target.rev_page = revision.rev_page" in sql
        assert "rev_timestamp >=" in sql
        assert "rev_timestamp <" in sql
        assert "count(revision.rev_id)" in sql
        assert result.schema == {
            "page_id": pl.Int64,
            "head": pl.Int64,
            "revisions": pl.Int64,
        }
