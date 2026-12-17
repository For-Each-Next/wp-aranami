"""Exercise saved observations across consumers."""

# Keep the offline suite's unittest exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
from contextlib import chdir
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import polars as pl
from wiki_fixtures import OfflineSite

from data import assessment_lists, project_base
from data.articles import current_assessments
from data.observations import membership_observed_at
from data.reports import ReportResult, ReportStore, report_key
from runtime.fetch.project_observations import DAILY_REPORTS, project_cycle
from runtime.reporting import assessment_lists as assessment_job
from shared.alert_sources import SPLIT_CATEGORY
from shared.config import TASK_DEFINITIONS
from shared.project_base import (
    CATEGORY_SCHEMA,
    MEMBER_SCHEMA,
    ProjectBase,
    template_names,
)
from shared.sources.cycle import selected_base
from shared.sources.quarry import projects
from shared.sources.quarry.heads import current_heads

_NOW = dt.datetime(2026, 11, 10, 0, 15, tzinfo=dt.UTC)
_CAPTURED = _NOW + dt.timedelta(seconds=3, microseconds=2000)
_PROJECT = "电子游戏"
_TEMPLATE = template_names("zhwiki")[0]


def _base() -> ProjectBase:
    """Build a current subject, its talk page, and captured relations.

    Returns:
        Typed rows from a single offline observation.
    """
    members = pl.DataFrame(
        [
            {
                "page_id": 1,
                "page_title": "Game",
                "page_namespace": 0,
                "page_revision": 101,
                "page_deleted": 0,
                "talk_page_id": 2,
                "talk_revision": 201,
                "talk_deleted": 0,
                "membership_project": _PROJECT,
                "pa_class": "B",
            }
        ],
        schema=MEMBER_SCHEMA,
    )
    categories = pl.DataFrame(
        [
            {
                "page_id": 2,
                "article_page_id": 1,
                "page_title": "Game",
                "page_namespace": 1,
                "page_latest": 201,
                "deleted": 0,
                "name": "推薦的新條目",
                "link_updated_at": _NOW,
            }
        ],
        schema=CATEGORY_SCHEMA,
    )
    return ProjectBase(
        observed_at=_CAPTURED,
        members=members,
        categories=categories,
        templates=pl.DataFrame({"page_id": [2], "name": [_TEMPLATE]}),
        intersections=pl.DataFrame({"page_id": [1], "project": ["公司"]}),
    )


class RefreshObservationTests(TestCase):
    """Share membership, visibility and relations across readers."""

    @staticmethod
    def test_readers_share_published_quarter() -> None:
        """Keep SQL time across late consumers and previews."""
        site = OfflineSite("zh", "wikipedia")
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.object(projects, "_replica") as replica,
        ):
            project_base.capture("zhwiki", _NOW, _base)
            for dry in (False, True):
                with (
                    project_cycle(
                        now=_NOW + dt.timedelta(minutes=10), dry=dry
                    ),
                    patch.object(
                        project_base, "read", wraps=project_base.read
                    ) as read,
                ):
                    rows = projects.query_pages_by_wikiproject(site, _PROJECT)
                    assert rows["page_revision"].to_list() == [101]
                    assert (
                        membership_observed_at("zhwiki", _PROJECT) == _CAPTURED
                    )
                    assert selected_base("zhwiki").observed_at == _CAPTURED
                    assert current_heads(site).select("page_id", [1, 2])[
                        "revision_id"
                    ].to_list() == [101, 201]
                    assert projects.category_members(
                        site, "新條目推薦候選", namespace=1
                    ).is_empty()
                    links = projects.category_observations(
                        site,
                        ["推薦的新條目"],
                        include_link_update=True,
                    )
                    assert links["link_updated_at"].to_list() == [_NOW]
                    assert projects.query_project_intersections(
                        site, _PROJECT, ["公司", "音乐"]
                    ).rows() == [(1, "公司")]
                    tags = projects.query_tags(
                        site,
                        rows,
                        [
                            ("DYK", "talk", "cat", "推薦的新條目"),
                            ("Banner", "talk", "tl", _TEMPLATE),
                        ],
                    )
                    assert tags["tags"].to_list() == [["DYK", "Banner"]]
                    read.assert_called_once()
                assert membership_observed_at("zhwiki", _PROJECT) is None
                assert selected_base("zhwiki") is None
                assert current_heads(site) is None
            assert not current_assessments.DEFAULT_PATH.exists()
            replica.assert_not_called()

    def test_assessment_lists_use_current_capture(self) -> None:
        """Require the current capture instead of the daily baseline."""
        site = OfflineSite("zh", "wikipedia")
        midnight = _NOW.replace(minute=0)
        now = _NOW + dt.timedelta(minutes=1)
        base = _base()
        first_base = replace(
            base,
            observed_at=midnight + dt.timedelta(seconds=5),
            members=base.members.with_columns(pl.lit("A").alias("pa_class")),
        )
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.object(assessment_job, "ASSESSMENT_LISTS", ()),
            patch.object(
                assessment_job, "read_current_pages", return_value=[]
            ) as pages,
        ):
            project_base.capture("zhwiki", midnight, lambda: first_base)
            daily = "assessment_lists" in DAILY_REPORTS
            with (
                project_cycle(now=_NOW, daily=daily),
                self.assertRaisesRegex(ValueError, "No committed"),
            ):
                assessment_job.fetch(site, now)
            project_base.capture("zhwiki", _NOW, lambda: base)
            with project_cycle(now=_NOW, daily=daily):
                observed_at, grades, _ = assessment_job.fetch(site, now)
            assert observed_at == _CAPTURED
            assert grades.get_column("pa_class").item() == "B"
            pages.assert_called_once_with(site, [])

    @staticmethod
    def test_empty_custom_and_dated_categories_reuse_coverage() -> None:
        """Retain confirmed settings and empty categories."""
        site = OfflineSite("zh", "wikipedia")
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.object(projects, "_replica") as replica,
        ):
            store = ReportStore()
            destination = TASK_DEFINITIONS["assessment_lists"].pages["Bplus"]
            key = report_key("assessment-lists", "zhwiki", destination)
            for index, (name, state) in enumerate((
                ("Custom_list", "unchanged"),
                ("Unconfirmed", "failed"),
            )):
                report = store.write(
                    key,
                    ReportResult(
                        family="assessment-lists",
                        tables={"members": pl.DataFrame({"page_id": [1]})},
                        metadata={"category_key": name},
                    ),
                    "",
                    run_id=uuid4().hex,
                    started_at=_NOW + dt.timedelta(seconds=index),
                    target={"site": "zhwiki", "title": destination},
                )
                store.set_publication(report, state)
            names = assessment_lists.saved_categories(Path.cwd())
            assert names == ("Custom_list",)
            categories = pl.DataFrame(
                [
                    {
                        "page_id": 25,
                        "page_namespace": 14,
                        "page_title": "June_2026",
                        "page_latest": 991,
                        "name": SPLIT_CATEGORY,
                    }
                ],
                schema=CATEGORY_SCHEMA,
            )
            base = replace(
                _base(), extra_categories=names, categories=categories
            )
            project_base.capture("zhwiki", _NOW, lambda: base)
            with project_cycle(now=_NOW):
                assert projects.category_members(
                    site, "Custom list", namespace=1
                ).is_empty()
                assert projects.category_observations(
                    site, ["June 2026"]
                ).is_empty()
            replica.assert_not_called()
