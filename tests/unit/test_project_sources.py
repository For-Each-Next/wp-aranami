"""Verify bounded project queries and ordered page preloading."""

from datetime import UTC, date, datetime
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
import pywikibot
from sqlalchemy import (
    Column,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    create_engine,
)
from wiki_fixtures import OfflineSite

from shared.project_base import CATEGORY_SCHEMA, DISCOVERY_SCHEMA, ProjectBase
from shared.sources import wiki
from shared.sources.cycle import source_cycle
from shared.sources.quarry import (
    Replica,
    discovery,
    projects,
    revisions,
    tables,
)


class TestProjectTags(TestCase):
    """Verify page-key joins and safe empty membership queries."""

    @staticmethod
    def test_tags_join_main_and_talk_ids_preserving_input_order() -> None:
        """Map talk tags to articles and deduplicate labels."""
        site = OfflineSite("zh", "wikipedia")
        pages = pl.DataFrame(
            {"page_id": [2, 1, 3], "talk_page_id": [102, 101, None]},
        )
        specs = (
            ("ALERT", "main", "cat", "Category:Flagged pages"),
            ("REVIEW", "talk", "tl", "模版:Review"),
            ("ALERT", "talk", "cat", "Category:Talk flag"),
        )
        with patch(
            "shared.sources.quarry.projects._tag_rows",
            side_effect=[
                pl.DataFrame({
                    "page_id": [1, 2],
                    "name": ["Flagged_pages"] * 2,
                }),
                pl.DataFrame({"page_id": [101, 101], "name": ["Review"] * 2}),
                pl.DataFrame({"page_id": [101], "name": ["Talk_flag"]}),
            ],
        ) as fetch:
            result = projects.query_tags(site, pages, specs)
        assert result["page_id"].to_list() == [2, 1, 3]
        assert result["tags"].to_list() == [["ALERT"], ["ALERT", "REVIEW"], []]
        assert dict(fetch.call_args_list[1].args[1]) == {"Review": "REVIEW"}
        assert fetch.call_args_list[1].args[2] == [102, 101]
        assert result.columns == ["page_id", "talk_page_id", "tags"]

    @staticmethod
    def test_empty_id_inputs_never_open_a_replica() -> None:
        """Return typed empty frames without an unrestricted query."""
        site = OfflineSite("zh", "wikipedia")
        pages = pl.DataFrame(
            schema={"page_id": pl.Int64, "talk_page_id": pl.Int64},
        )
        with patch("shared.sources.quarry.projects._replica") as replica:
            tagged = projects.query_tags(
                site,
                pages,
                [("N", "main", "cat", "Needs attention")],
            )
        replica.assert_not_called()
        assert tagged.schema["tags"] == pl.List(pl.String)


class TestProjectStatements(TestCase):
    """Verify actual QueryFrame bindings and metadata restrictions."""

    @staticmethod
    def test_tag_history_skips_edit_summaries() -> None:
        """Read the revision pair, placement time and public editor."""
        site = OfflineSite("zh", "wikipedia")
        stamp = datetime(2026, 6, 16, 2, 48, 2, tzinfo=UTC)
        window = revisions.RevisionWindow(1, stamp)
        columns = (
            "window",
            "page_id",
            "revision_id",
            "parent_id",
            "timestamp",
            "size",
            "text_visible",
            "author",
        )
        values = (0, 1, 10, 9, "20260616024802", 140, True, "Editor")
        with patch(
            "shared.sources.quarry.query._fetch",
            return_value=(columns, [values]),
        ) as fetch:
            (row,) = revisions.bounded_page_revisions(site, [window], limit=1)[
                window
            ]
        assert "comment" not in str(fetch.call_args.args[1].compile())
        assert (row.revision_id, row.parent_id) == (10, 9)
        assert row.timestamp == stamp
        assert row.author == "Editor"

    @staticmethod
    def test_category_members_apply_explicit_main_namespace_filter() -> None:
        """Apply namespace zero to coverage from the selected query."""
        site = OfflineSite("zh", "wikipedia")
        rows = pl.DataFrame(
            [
                {
                    "name": "Video_games",
                    "page_namespace": ns,
                    "page_id": ns + 1,
                    "page_title": "Game",
                }
                for ns in (0, 1)
            ],
            schema=CATEGORY_SCHEMA,
        )
        base = ProjectBase(
            datetime(2026, 12, 1, tzinfo=UTC),
            pl.DataFrame(),
            rows,
            extra_categories=("Video_games",),
        )
        with source_cycle(base_reader=lambda _: base):
            result = projects.category_members(
                site,
                "Category:Video games",
                namespace=0,
            )
        assert result.rows() == [(1, 0, "Game")]
        assert result.schema == {
            "page_id": pl.Int64,
            "page_namespace": pl.Int64,
            "page_title": pl.String,
        }

    @staticmethod
    def test_talk_category_members_include_stable_article_ids() -> None:
        """Keep article and talk-page IDs distinct in category rows."""
        site = OfflineSite("zh", "wikipedia")
        columns = (
            "page_id",
            "page_namespace",
            "page_title",
            "article_page_id",
        )
        base = ProjectBase(
            datetime(2026, 12, 1, tzinfo=UTC),
            pl.DataFrame(),
            pl.DataFrame(schema=CATEGORY_SCHEMA),
        )
        with (
            source_cycle(base_reader=lambda _: base),
            patch(
                "shared.sources.quarry.query._fetch",
                return_value=(
                    columns,
                    [(11, 1, "Game", 7), (12, 1, "Orphan", None)],
                ),
            ) as fetch,
        ):
            result = projects.category_members(
                site,
                "Category:Assessed games",
                namespace=1,
            )
        statement = fetch.call_args.args[1]
        compiled = statement.compile()
        assert statement.is_select
        assert "LEFT OUTER JOIN page AS article" in str(compiled)
        assert "article.page_title = page.page_title" in str(compiled)
        assert compiled.params["page_namespace_1"] == 1
        assert compiled.params["page_namespace_2"] == 0
        assert compiled.params["page_namespace_3"] == 1
        assert result["page_id"].to_list() == [11, 12]
        assert result["article_page_id"].to_list() == [7, None]
        assert result.schema["article_page_id"] == pl.Int64

    @staticmethod
    def test_project_name_is_bound() -> None:
        """Bind project names to the shared SQL membership branch."""
        name = "Project with ' quotes; and spaces"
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
        statement = projects.membership_rows(
            (name,), tables.Page.__table__.alias("talk")
        )
        compiled = statement.compile()
        assert statement.is_select
        assert [name] in compiled.params.values()
        assert name not in str(compiled)
        assert "talk.page_namespace" in str(compiled)
        assert "JOIN revision" in str(compiled)
        assert "page.page_latest AS page_revision" in str(compiled)
        assert "talk.page_latest AS talk_revision" in str(compiled)
        assert "page_props" not in str(compiled)
        assert tuple(statement.selected_columns.keys()) == columns

    @staticmethod
    def test_replica_titles_cannot_trigger_interwiki_requests() -> None:
        """Keep literal colon prefixes in their observed namespace."""
        site = OfflineSite("en", "wikipedia")
        frame = pl.DataFrame({
            "page_namespace": [0, 0, 14],
            "page_title": ["NG:_Dev.Team", "Talk:Literal_title", "NG:_Games"],
            "talk_page_id": [10, 11, 12],
        })
        with patch.object(
            site,
            "interwiki",
            side_effect=AssertionError("network"),
            create=True,
        ):
            result = projects._with_titles(site, frame)  # ruff: ignore[private-member-access]
        assert result["full_title"].to_list() == [
            "NG: Dev.Team",
            "Talk:Literal title",
            "Category:NG: Games",
        ]
        assert result["talk_title"].to_list() == [
            "Talk:NG: Dev.Team",
            "Talk:Talk:Literal title",
            "Category talk:NG: Games",
        ]

    @staticmethod
    def test_project_references_use_the_same_membership_observation() -> None:
        """Keep nullable revision references without extra reads."""
        site = OfflineSite("zh", "wikipedia")
        frame = pl.DataFrame({
            "page_id": [7, 8, 9],
            "page_namespace": [0, 14, 0],
            "page_title": ["Video_game", "Games", "No_talk"],
            "page_revision": [101, 103, 105],
            "talk_page_id": [11, 12, None],
            "talk_revision": [102, 104, None],
        })
        selected = Mock(return_value=frame)
        with source_cycle(membership_reader=selected):
            result = projects.query_pages_by_wikiproject(site, "Games")
        selected.assert_called_once_with(site, "Games")
        assert result["full_title"].to_list() == [
            "Video game",
            "Category:Games",
            "No talk",
        ]
        assert result["talk_title"].to_list() == [
            "Talk:Video game",
            "Category talk:Games",
            None,
        ]
        assert result["page_revision"].to_list() == [101, 103, 105]
        assert result["talk_revision"].to_list() == [102, 104, None]
        assert result["talk_page_id"].to_list() == [11, 12, None]

    @staticmethod
    def test_discovery_binds_dates_and_tag_in_one_query() -> None:
        """Select creations and eligible rewrites in one UTC window."""
        statement = discovery.discovery_statement(date(2026, 9, 2))
        compiled = statement.compile()
        query = str(compiled)
        assert list(statement.selected_columns.keys()) == list(
            DISCOVERY_SCHEMA
        )
        assert compiled.params["rev_timestamp_1"] == "20260901000000"
        assert compiled.params["rev_timestamp_2"] == "20260902000000"
        assert compiled.params["ctd_name_1"] == "mw-removed-redirect"
        assert "mw-removed-redirect" not in query
        assert "change_tag.ct_rev_id = revision.rev_id" in query
        assert "revision.rev_page = page.page_id" in query
        assert "revision.rev_timestamp >=" in query
        assert "revision.rev_timestamp <" in query
        assert compiled.params["rev_parent_id_1"] == 0
        assert compiled.params["page_is_redirect_1"] == 0
        assert "page.page_namespace %" in query
        assert "page.page_namespace !=" in query
        assert "discovery_head.rev_id = page.page_latest" in query

    @staticmethod
    def test_no_discovery_candidates_retains_schema() -> None:
        """Preserve the complete source schema even on quiet days."""
        with patch(
            "shared.sources.quarry.query._fetch",
            return_value=(tuple(DISCOVERY_SCHEMA), []),
        ) as fetch:
            result = discovery.recover_discovery("zhwiki", date(2026, 9, 2))
        fetch.assert_called_once()
        assert result.is_empty()
        assert result.schema == DISCOVERY_SCHEMA

    @staticmethod
    def test_discovery_filters_daily_events_and_hides_authors() -> None:
        """Retain daily creations and rewrites with exact heads."""
        created, suppressed = 90, 80
        metadata = MetaData()
        page = Table(
            "page",
            metadata,
            Column("page_id", Integer),
            Column("page_namespace", Integer),
            Column("page_title", LargeBinary),
            Column("page_latest", Integer),
            Column("page_is_redirect", Integer),
        )
        revision = Table(
            "revision",
            metadata,
            Column("rev_id", Integer),
            Column("rev_page", Integer),
            Column("rev_timestamp", LargeBinary),
            Column("rev_parent_id", Integer),
            Column("rev_actor", Integer),
            Column("rev_deleted", Integer),
        )
        actor = Table(
            "actor",
            metadata,
            Column("actor_id", Integer),
            Column("actor_user", Integer),
        )
        tag = Table(
            "change_tag",
            metadata,
            Column("ct_rev_id", Integer),
            Column("ct_tag_id", Integer),
        )
        definition = Table(
            "change_tag_def",
            metadata,
            Column("ctd_id", Integer),
            Column("ctd_name", LargeBinary),
        )
        engine = create_engine("sqlite://")
        replica = Replica("zhwiki")
        replica._engine = engine  # ruff: ignore[private-member-access]
        try:
            with engine.begin() as connection:
                metadata.create_all(connection)
                connection.execute(
                    actor.insert(),
                    [{"actor_id": 1, "actor_user": 42}],
                )
                connection.execute(
                    page.insert(),
                    [
                        {
                            "page_id": identifier,
                            "page_namespace": namespace,
                            "page_title": f"Game_{identifier}".encode(),
                            "page_latest": identifier * 10,
                            "page_is_redirect": redirect,
                        }
                        for identifier, namespace, redirect in (
                            (8, 4, 0),
                            (1, 0, 0),
                            (2, 0, 1),
                            (3, 2, 0),
                            (4, 1, 0),
                            (5, 0, 0),
                            (6, 0, 0),
                            (7, 0, 0),
                            (9, 0, 0),
                        )
                    ],
                )
                connection.execute(
                    revision.insert(),
                    [
                        {
                            "rev_id": identifier,
                            "rev_page": page_id,
                            "rev_timestamp": timestamp,
                            "rev_parent_id": 0
                            if identifier == created
                            else 999,
                            "rev_actor": 1,
                            "rev_deleted": 4
                            if identifier == suppressed
                            else 0,
                        }
                        for identifier, page_id, timestamp in (
                            (80, 8, b"20260901235959"),
                            (10, 1, b"20260901000000"),
                            (11, 1, b"20260901120000"),
                            (20, 2, b"20260901120000"),
                            (30, 3, b"20260901120000"),
                            (40, 4, b"20260901120000"),
                            (50, 5, b"20260831235959"),
                            (60, 6, b"20260902000000"),
                            (70, 7, b"20260901120000"),
                            (90, 9, b"20260901120000"),
                            (100, 100, b"20260901120000"),
                        )
                    ],
                )
                connection.execute(
                    tag.insert(),
                    [
                        {"ct_rev_id": identifier, "ct_tag_id": tag_id}
                        for identifier, tag_id in (
                            (80, 1),
                            (10, 1),
                            (11, 1),
                            (20, 1),
                            (30, 1),
                            (40, 1),
                            (50, 1),
                            (60, 1),
                            (70, 2),
                            (100, 1),
                        )
                    ],
                )
                connection.execute(
                    definition.insert(),
                    [
                        {"ctd_id": 1, "ctd_name": b"mw-removed-redirect"},
                        {
                            "ctd_id": 2,
                            "ctd_name": b"mw-removed-redirect-extra",
                        },
                    ],
                )
            with patch.object(discovery, "Replica", return_value=replica):
                result = discovery.recover_discovery(
                    "zhwiki",
                    date(2026, 9, 2),
                )
            assert result.sort("page_id").select(
                "page_id",
                "page_revision",
                "converted",
                "user_id",
            ).rows() == [
                (1, 10, 1, 42),
                (1, 10, 1, 42),
                (8, 80, 1, None),
                (9, 90, 0, 42),
            ]
        finally:
            engine.dispose()


class TestPageCreationMetadata(TestCase):
    """Verify bounded identity queries and original revision times."""

    @staticmethod
    def test_empty_titles_never_open_a_replica() -> None:
        """Retain the result schema without querying unrelated pages."""
        with patch("shared.sources.quarry.projects._replica") as replica:
            result = projects.page_creation_metadata(
                OfflineSite("zh", "wikipedia"),
                [],
            )
        replica.assert_not_called()
        assert result.is_empty()
        assert result.schema == {
            "full_title": pl.String,
            "page_id": pl.Int64,
            "created_at": pl.Datetime(time_unit="us", time_zone="UTC"),
        }

    @staticmethod
    def test_titles_normalize_bind_and_deduplicate_before_batching() -> None:
        """Normalize namespace aliases and bound database-title keys."""
        site = OfflineSite("zh", "wikipedia")
        titles = [
            "PJ:Good_games",
            "WikiProject:Good games",
            "维基专题:Good games#Details",
            *[f"Game {number}" for number in range(1000)],
            "Game_0",
        ]
        with patch(
            "shared.sources.quarry.query._fetch",
            return_value=(
                ("page_id", "page_namespace", "page_title", "created_at"),
                [],
            ),
        ) as fetch:
            result = projects.page_creation_metadata(site, titles)
        batches = []
        for call in fetch.call_args_list:
            replica, statement, _ = call.args
            compiled = statement.compile()
            assert replica.project == "zhwiki"
            assert statement.is_select
            assert tuple(statement.selected_columns.keys()) == (
                "page_id",
                "page_namespace",
                "page_title",
                "created_at",
            )
            query = str(compiled)
            assert "min(revision.rev_timestamp)" in query
            assert "revision.rev_page = page.page_id" in query
            assert "page_is_redirect" not in query
            assert "Good_games" not in query
            batches.append(compiled.params["param_1"])
        assert [len(batch) for batch in batches] == [500, 500, 1]
        assert [key for batch in batches for key in batch] == [
            (102, "Good_games"),
            *[(0, f"Game_{number}") for number in range(1000)],
        ]
        assert result.is_empty()
        assert result.schema["created_at"] == pl.Datetime(
            time_unit="us",
            time_zone="UTC",
        )

    @staticmethod
    def test_unavailable_revision_time_remains_null() -> None:
        """Keep page identities without inventing a creation date."""
        with patch(
            "shared.sources.quarry.query._fetch",
            return_value=(
                ("page_id", "page_namespace", "page_title", "created_at"),
                [(123, 102, "Good_games", None)],
            ),
        ):
            result = projects.page_creation_metadata(
                OfflineSite("zh", "wikipedia"),
                ["PJ:Good games"],
            )
        assert result.to_dicts() == [
            {
                "full_title": "WikiProject:Good games",
                "page_id": 123,
                "created_at": None,
            },
        ]
        assert result.schema["created_at"] == pl.Datetime(
            time_unit="us",
            time_zone="UTC",
        )

    @staticmethod
    def test_query_reads_first_revision_for_each_current_identity() -> None:
        """Keep original times for rewrites and current redirects."""
        metadata = MetaData()
        page = Table(
            "page",
            metadata,
            Column("page_id", Integer),
            Column("page_namespace", Integer),
            Column("page_title", LargeBinary),
            Column("page_is_redirect", Integer),
        )
        revision = Table(
            "revision",
            metadata,
            Column("rev_id", Integer),
            Column("rev_page", Integer),
            Column("rev_timestamp", LargeBinary),
        )
        engine = create_engine("sqlite://")
        replica = Replica("zhwiki")
        replica._engine = engine  # ruff: ignore[private-member-access]
        try:
            with engine.begin() as connection:
                metadata.create_all(connection)
                connection.execute(
                    page.insert(),
                    [
                        {
                            "page_id": identifier,
                            "page_namespace": namespace,
                            "page_title": title,
                            "page_is_redirect": redirect,
                        }
                        for identifier, namespace, title, redirect in (
                            (7, 0, b"Game", 1),
                            (8, 4, b"Good_games", 0),
                            (9, 0, b"No_history", 0),
                            (10, 0, b"Good_games", 0),
                        )
                    ],
                )
                connection.execute(
                    revision.insert(),
                    [
                        {
                            "rev_id": identifier,
                            "rev_page": page_id,
                            "rev_timestamp": timestamp,
                        }
                        for identifier, page_id, timestamp in (
                            (1, 7, b"20260901120000"),
                            (2, 7, b"20260805112233"),
                            (3, 8, b"20260901000000"),
                            (4, 8, b"20240101000000"),
                            (5, 10, b"20000101000000"),
                        )
                    ],
                )
            with patch(
                "shared.sources.quarry.projects._replica",
                return_value=replica,
            ):
                result = projects.page_creation_metadata(
                    OfflineSite("zh", "wikipedia"),
                    ["Game", "Project:Good games", "No history", "Missing"],
                )
            assert result.to_dicts() == [
                {
                    "full_title": "Game",
                    "page_id": 7,
                    "created_at": datetime(2026, 8, 5, 11, 22, 33, tzinfo=UTC),
                },
                {
                    "full_title": "Wikipedia:Good games",
                    "page_id": 8,
                    "created_at": datetime(2024, 1, 1, tzinfo=UTC),
                },
                {
                    "full_title": "No history",
                    "page_id": 9,
                    "created_at": None,
                },
            ]
        finally:
            engine.dispose()


class TestWikiPreloading(TestCase):
    """Verify caller order and explicit missing-page results."""

    @staticmethod
    def test_title_preloading_restores_requested_order() -> None:
        """Return loaded objects in their original request order."""
        site = OfflineSite("zh", "wikipedia")
        first = pywikibot.Page(site, "First")
        second = pywikibot.Page(site, "Missing")
        with patch.object(pywikibot.Page, "botMayEdit", return_value=True):
            first.text = "loaded text"
            second.text = ""
        with patch(
            "shared.sources.wiki.pagegenerators.PreloadingGenerator",
            return_value=[second, first],
        ) as preload:
            pages = wiki.read_pages(site, ["First", "Missing", "First"])
        assert pages == [first, second]
        assert pages[0] is first
        assert pages[1] is second
        assert not pages[1].text
        assert len(preload.call_args.args[0]) == 2  # ruff: ignore[magic-value-comparison]

    def test_omitted_preload_response_is_reported(self) -> None:
        """Report incomplete preloading responses explicitly."""
        site = OfflineSite("zh", "wikipedia")
        with (
            patch(
                "shared.sources.wiki.pagegenerators.PreloadingGenerator",
                return_value=[],
            ),
            self.assertRaises(RuntimeError),  # ruff: ignore[pytest-unittest-raises-assertion]
        ):
            wiki.read_pages(site, ["Missing response"])

    @staticmethod
    def test_empty_preload_inputs_do_not_create_generators() -> None:
        """Avoid generator work for empty title and ID requests."""
        site = OfflineSite("zh", "wikipedia")
        with patch(
            "shared.sources.wiki.pagegenerators.PreloadingGenerator",
        ) as preload:
            assert wiki.read_pages(site, []) == []
            assert wiki.read_current_page_ids(site, []) == []
        preload.assert_not_called()
