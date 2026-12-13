"""Exercise scheduled project queries against local wiki tables."""

from __future__ import annotations

import datetime as dt
from contextlib import chdir, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import Mock, patch

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
)

from data import enwiki, project_base, project_data
from data.articles import (
    assessment_comparison,
    current_assessments,
    project_links,
    query_index,
)
from data.observations import membership_observed_at, page_input_keys
from runtime.fetch.project_observations import project_cycle
from runtime.services.workloads import run_workload
from shared.sources.quarry import Replica, projects, query, revisions, tables
from shared.support.cache import clear_runtime_cache
from shared.toolforge.jobs import PROJECT_REFRESH, WEB_QUERY

if TYPE_CHECKING:
    from sqlalchemy import Engine

_MIDNIGHT = dt.datetime(2026, 11, 26, tzinfo=dt.UTC)
_NEXT = _MIDNIGHT + dt.timedelta(minutes=15)
_PROJECTS = {"zhwiki": "电子游戏", "enwiki": "Video games"}
_TITLES = {"zhwiki": "游戏", "enwiki": "Game"}
_TASKFORCE = "电子游戏/任天堂工作组"
_EDIT = 103
_DELAYS = {"zhwiki": 4, "enwiki": 11, "wikidatawiki": 19}


def _completion(wiki: str, slot: dt.datetime) -> dt.datetime:
    return slot + dt.timedelta(seconds=_DELAYS[wiki], microseconds=234567)


def _schema() -> MetaData:
    """Use the adapter's column codecs on unconstrained local tables.

    Returns:
        SQLite fixtures without MySQL indexes or server defaults.
    """
    schema = MetaData()
    Table("heartbeat", schema, Column("last_updated", String))
    for name in (
        "page",
        "revision",
        "page_props",
        "actor",
        "categorylinks",
        "linktarget",
        "page_assessments",
        "page_assessments_projects",
        "templatelinks",
        "pagelinks",
        "redirect",
        "change_tag",
        "change_tag_def",
        "wb_items_per_site",
    ):
        original = tables.Base.metadata.tables[name]
        Table(
            name,
            schema,
            *(
                Column(
                    field.name,
                    Integer if isinstance(field.type, Integer) else field.type,
                )
                for field in original.c
            ),
        )
    return schema


def _populate(engine: Engine, wiki: str, slot: dt.datetime) -> None:
    """Seed matching IDs on separate wikis and advance one talk page."""
    schema = _schema()
    table = schema.tables
    with engine.begin() as connection:
        schema.create_all(connection)
        if wiki == "wikidatawiki":
            connection.execute(
                table["wb_items_per_site"].insert(),
                [
                    {
                        "ips_item_id": 12,
                        "ips_site_id": site,
                        "ips_site_page": title,
                    }
                    for site, title in _TITLES.items()
                ],
            )
            return
        connection.connection.driver_connection.create_function(
            "date_format",
            2,
            lambda stamp, _fmt: dt.datetime.fromisoformat(stamp).strftime(
                "%Y%m%d%H%M%S"
            ),
        )

        def add(name: str, **fields: object) -> None:
            connection.execute(table[name].insert(), fields)

        add("heartbeat", last_updated=slot.isoformat())
        add("actor", actor_id=1, actor_user=67, actor_name="Editor")
        changed = wiki == "zhwiki" and slot == _NEXT
        talk = _EDIT if changed else 102
        for namespace, revision in enumerate((101, talk)):
            page = 7 + namespace
            moment = (
                "20261126001000" if revision == _EDIT else "20261125235000"
            )
            add(
                "page",
                page_id=page,
                page_namespace=namespace,
                page_title=_TITLES[wiki],
                page_latest=revision,
                page_is_redirect=0,
                page_len=220,
                page_touched=moment,
            )
            add(
                "revision",
                rev_id=revision,
                rev_page=page,
                rev_timestamp=moment,
                rev_actor=1,
                rev_deleted=5 if changed and not namespace else 0,
                rev_parent_id=102 if revision == _EDIT else 0,
            )
        add(
            "page_props",
            pp_page=7,
            pp_propname="wikibase_item",
            pp_value="Q12",
        )
        names = [_PROJECTS[wiki]]
        if wiki == "zhwiki":
            names.append(_TASKFORCE)
            add(
                "page",
                page_id=9,
                page_namespace=0,
                page_title="旧名",
                page_latest=99,
                page_is_redirect=1,
                page_len=30,
            )
            add("revision", rev_page=9, rev_id=99, rev_deleted=0)
            add("redirect", rd_from=9, rd_namespace=0, rd_title=_TITLES[wiki])
        for number, name in enumerate(names, start=1):
            add(
                "page_assessments_projects",
                pap_project_id=number,
                pap_project_title=name,
            )
            add(
                "page_assessments",
                pa_page_id=7,
                pa_project_id=number,
                pa_class="优良" if changed else "B",
                pa_importance="High",
                pa_page_revision=talk,
            )
        add(
            "linktarget",
            lt_id=41,
            lt_namespace=14,
            lt_title="乙级电子游戏条目"
            if wiki == "zhwiki"
            else "Good_article_nominees",
        )
        add(
            "categorylinks", cl_from=8, cl_target_id=41, cl_timestamp=_MIDNIGHT
        )


class TestRefreshPipeline(TestCase):
    """Carry revisions and timestamps through public readers."""

    def _capture(self, slot: dt.datetime) -> None:
        """Count every statement across a refresh and a retry."""
        calls = []
        clock = Mock(UTC=dt.UTC)
        engines = {}
        for wiki in _DELAYS:
            engine = create_engine(
                "sqlite://",
                execution_options={
                    "schema_translate_map": {"heartbeat_p": None}
                },
            )
            self.addCleanup(engine.dispose)
            _populate(engine, wiki, slot)
            engines[wiki] = engine

            def executed(*_args: object, database: str = wiki) -> None:
                calls.append(database)
                clock.datetime.now.return_value = _completion(database, slot)

            event.listen(engine, "after_cursor_execute", executed)
        with (
            redirect_stderr(StringIO()) as diagnostics,
            patch.object(query, "dt", clock),
            patch.object(
                Replica,
                "engine",
                property(lambda replica: engines[replica.project]),
            ),
        ):
            run_workload("fetch", PROJECT_REFRESH, slot)
            clear_runtime_cache()
            run_workload(
                "fetch", PROJECT_REFRESH, slot + dt.timedelta(minutes=8)
            )
            run_workload("fetch", WEB_QUERY, slot)
        assert sorted(calls) == sorted(_DELAYS), diagnostics.getvalue()

    def test_shared_live_and_daily_inputs(self) -> None:
        """Reuse each database observation in both outputs."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(runtime))
        self._capture(_MIDNIGHT)
        self._capture(_NEXT)

        with patch.object(
            Replica, "engine", property(lambda _: self.fail("Reader SQL"))
        ):
            for daily, slot in ((False, _NEXT), (True, _MIDNIGHT)):
                with project_cycle(now=_NEXT, daily=daily):
                    for wiki, project in _PROJECTS.items():
                        site = Mock()
                        site.dbName.return_value = wiki
                        members = projects.query_pages_by_wikiproject(
                            site, project, include_titles=False
                        )
                        expected = (
                            _EDIT if wiki == "zhwiki" and not daily else 102
                        )
                        assert members.select(
                            "page_title", "page_revision", "talk_revision"
                        ).rows() == [(_TITLES[wiki], 101, expected)]
                        # Daily membership also uses current visibility.
                        visible = revisions.revision_text_visibility(
                            site, [101]
                        )
                        assert visible.rows() == [(7, 101, wiki == "enwiki")]
                        if not daily:
                            assert members["page_user"].to_list() == [
                                None if wiki == "zhwiki" else "Editor"
                            ]
                        assert membership_observed_at(
                            wiki, project
                        ) == _completion(wiki, slot)
                    assert page_input_keys().sort("wiki")[
                        "talk_page_latest"
                    ].to_list() == [102, 102 if daily else _EDIT]
            self._check_projections(runtime)

    @staticmethod
    def _check_projections(runtime: Path) -> None:
        """Match directory, assessment and daily source instants."""
        for wiki, project in _PROJECTS.items():
            frozen = project_data.read_snapshot(
                wiki, project, _MIDNIGHT.date()
            )
            assert frozen is not None
            assert (
                frozen.manifest["calculated_at"]
                == _completion(wiki, _MIDNIGHT).isoformat()
            )
            assert frozen.tables["members"]["taskforces"].to_list() == [
                [_TASKFORCE] if wiki == "zhwiki" else []
            ]
            assert project_base.observed_at(wiki) == _completion(wiki, _NEXT)
            site = wiki.removesuffix("wiki")
            index = query_index.load(runtime, subject_site=site)
            assert index is not None
            assert index.observed_at == _completion(wiki, _NEXT).isoformat()
            assert index.read(site, "subjects")["title"].to_list() == [
                _TITLES[wiki]
            ]
            # Omit hidden text from relationship evidence.
            assert sorted(index.read(site, "plan")["revision"]) == (
                [_EDIT] if wiki == "zhwiki" else [101, 102]
            )
        redirects = project_base.table("zhwiki", "redirects", daily=True)
        assert redirects.select(
            "page_id", "page_revision", "depth"
        ).rows() == [(9, 99, 1)]
        retained = project_base.members(
            "zhwiki", _PROJECTS["zhwiki"], daily=True
        )
        assert retained.select("page_user", "page_user_id").rows() == [
            (None, None)
        ]
        stamp = _completion("zhwiki", _NEXT)
        live = current_assessments.load(current_assessments.DEFAULT_PATH)
        assert live.select("observed_at", "pa_class").rows() == [
            (stamp, "优良")
        ]
        comparison = assessment_comparison.read()
        assert comparison["pageassessments_observed_at"] == stamp.isoformat()
        assert comparison["category_observed_at"] == stamp.isoformat()
        english = enwiki.current_snapshot(runtime, _NEXT.date(), cycle=_NEXT)
        assert english is not None
        assert (
            english.manifest["calculated_at"]
            == _completion("enwiki", _NEXT).isoformat()
        )
        assert enwiki.key_pages(**english.tables)["en_reviews"].to_list() == [
            "GAN"
        ]
        links = project_links.counterparts(
            runtime, "enwiki", observed_at=_completion("enwiki", _NEXT)
        )
        assert links.rows() == [(7, "游戏", "优良")]
        daily = project_links.latest_comparison(runtime)
        assert daily is not None
        assert (
            daily.manifest["calculated_at"]
            == _completion("wikidatawiki", _MIDNIGHT).isoformat()
        )
