"""Keep delayed Pageviews rankings on the midnight population."""

# Exercise source-selection boundaries with a real snapshot store.
# ruff: file-ignore[private-member-access]

import datetime as dt
from contextlib import chdir
from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from dateutil.relativedelta import relativedelta
from wiki_fixtures import OfflineSite

from data import project_data
from data.observations import project_snapshot_references
from data.pageview_types import ReportPeriod, ReportSettings, TaskForce
from runtime.fetch.project_observations import project_cycle
from runtime.reporting import JobContext, pageviews as job
from shared.sources.quarry import projects
from tasks.zhwiki import pageviews
from updater.services.zhwiki import pageviews as rendering

_DAY = dt.date(2026, 11, 3)
_PERIOD = ReportPeriod("daily", relativedelta(days=1))
_SETTINGS = ReportSettings(
    project="Games",
    periods=(_PERIOD,),
    task_forces=(TaskForce("Team", "team"),),
    task_force_period=_PERIOD,
    project_tag="games",
)


def _members() -> pl.DataFrame:
    """Create midnight source rows with every required project fact.

    Returns:
        Two assessed members, including one later removed from scope.
    """
    return pl.DataFrame(
        {
            "page_id": [1, 2],
            "page_namespace": [0, 0],
            "page_title": ["Midnight_title", "Later_removed"],
            "page_revision": [11, 22],
            "talk_revision": [111, 222],
            "pa_class": ["B", "Start"],
            "pa_importance": ["High", "Mid"],
            "talk_page_id": [101, 102],
            "page_is_redirect": [0, 0],
            "page_length": [100, 200],
        },
        schema={
            "page_id": pl.Int64,
            "page_namespace": pl.Int64,
            "page_title": pl.String,
            "page_revision": pl.Int64,
            "talk_revision": pl.Int64,
            "pa_class": pl.String,
            "pa_importance": pl.String,
            "talk_page_id": pl.Int64,
            "page_is_redirect": pl.Int64,
            "page_length": pl.Int64,
        },
    )


def _capture(
    boundary: dt.date,
    parent: pl.DataFrame,
    team: pl.DataFrame,
) -> None:
    """Save the selected day with a distinct Replica completion."""
    members = parent.with_columns(
        pl
        .when(pl.col("page_id").is_in(team["page_id"].implode()))
        .then(pl.lit(["Games/Team"]))
        .otherwise(pl.lit([]))
        .alias("taskforces"),
    ).rename({"page_revision": "rev_id", "talk_revision": "talk_page_rev"})
    instant = dt.datetime.combine(boundary, dt.time(second=7), dt.UTC)
    project_data.ensure_snapshot(
        "zhwiki",
        "Games",
        boundary,
        observed_at=instant + dt.timedelta(minutes=5),
        load_members=lambda _: (members, instant),
    )


def _traffic(
    _site: object,
    titles: list[str],
    intervals: tuple[tuple[dt.date, dt.date], ...],
    **_options: object,
) -> pl.DataFrame:
    """Provide delayed traffic for the caller's selected title cohort.

    Returns:
        Measured totals for every requested title and interval.
    """
    return (
        pl
        .DataFrame({"title": titles})
        .join(
            pl.DataFrame(
                intervals,
                schema={"start": pl.Date, "stop": pl.Date},
                orient="row",
            ),
            how="cross",
        )
        .with_columns(
            pl.lit(100, dtype=pl.Int64).alias("views"),
            pl.lit(value=True).alias("observed"),
        )
    )


class TestPageviewsMidnightCohort(TestCase):
    """Use frozen names and assessments when traffic arrives later."""

    @staticmethod
    def test_midnight_retry_finishes_the_preceding_cycle_only() -> None:
        """Finish November 2 before November 3 traffic is eligible."""
        now = dt.datetime(2026, 11, 4, 1, tzinfo=dt.UTC)
        day = dt.date(2026, 11, 2)
        text = (
            '<!-- aranami begin="page_views" -->'
            "<!-- report date 2026-11-01 -->"
            '<!-- aranami end="page_views" -->'
        )
        report = SimpleNamespace(data_date=day)
        with (
            patch.object(job, "completed_until", return_value=None),
            patch.object(
                job,
                "read_destination",
                return_value=SimpleNamespace(text=text, revision_id=4),
            ),
            patch.object(
                pageviews, "prepare_downloads", return_value=day
            ) as downloads,
            patch.object(pageviews, "prepare_report", return_value=report),
        ):
            inputs = job.fetch(OfflineSite("zh", "wikipedia"), now)
        assert inputs == (text, 4, dt.date(2026, 11, 1), (report,), day)
        assert downloads.call_args.args[1:] == (day, day)

    def test_incomplete_sequence_fails_before_publication(self) -> None:
        """Reject saved reports that skip an intermediate date."""
        report = SimpleNamespace(data_date=_DAY)
        inputs = ("", 4, dt.date(2026, 11, 1), (report,), _DAY)
        with (
            patch.object(job, "job_run") as publish,
            self.assertRaisesRegex(ValueError, "sequence"),  # ruff: ignore[pytest-unittest-raises-assertion]
        ):
            job.run(inputs=inputs)
        publish.assert_not_called()

    @staticmethod
    def test_current_marker_needs_live_confirmation() -> None:
        """Leave completion due if the selected baseline is stale."""
        context = JobContext(OfflineSite("zh", "wikipedia"), _DAY, dry=False)
        text = "<!-- report date 2026-11-03 -->"
        inputs = (text, 9, _DAY, (), _DAY)
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.object(JobContext, "publish", return_value=False) as publish,
            patch.object(job, "record_completion") as complete,
        ):
            assert job.run(inputs=inputs, context=context) is None
        complete.assert_not_called()
        proposal = publish.call_args.args[0]
        assert proposal.original_text == proposal.text == text
        assert proposal.original_revision == inputs[1]

    @staticmethod
    def test_evening_traffic_uses_project_and_taskforce_snapshots() -> None:
        """Keep midnight members and metadata at the evening run."""
        site = OfflineSite("zh", "wikipedia")
        midnight = dt.datetime.combine(_DAY, dt.time(), dt.UTC)
        parent = _members()
        team = parent.head(1).with_columns(
            pl.lit("Taskforce_earlier_title").alias("page_title"),
            pl.lit("C").alias("pa_class"),
            pl.lit("Low").alias("pa_importance"),
        )
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.dict(
                project_data.PROJECT_DATA_TASKFORCES,
                {("zhwiki", "Games"): ("Games/Team",)},
            ),
        ):
            _capture(_DAY, parent, team)
            with (
                patch.object(projects, "_replica") as live,
                patch.object(
                    pageviews,
                    "aggregate_views",
                    side_effect=_traffic,
                ),
                patch.object(pageviews.PageviewsCache, "load"),
                patch.object(
                    pageviews,
                    "_site_top_ranks",
                    return_value=pl.DataFrame(
                        schema={
                            "title": pl.String,
                            "start": pl.Date,
                            "stop": pl.Date,
                            "top": pl.Int64,
                        },
                    ),
                ),
                project_cycle(
                    now=midnight + dt.timedelta(days=1, hours=18, minutes=59),
                    daily=True,
                    boundary_date=_DAY,
                ),
                pageviews.download_batch(),
            ):
                prepared = pageviews.prepare_report(
                    site,
                    _DAY,
                    settings=_SETTINGS,
                )
                references = project_snapshot_references()
            live.assert_not_called()
        assert prepared.result.provenance["observed_at"] == (
            "2026-11-03T00:00:07.000000+00:00"
        )
        assert prepared.result.provenance["project_snapshots"] == references
        rows = prepared.result.tables["rankings"]
        parent_rows = rows.filter(pl.col("project") == "Games").sort("page_id")
        team_rows = rows.filter(pl.col("project") == "Games/Team")
        assert parent_rows.select(
            "page_id",
            "title",
            "class",
            "importance",
        ).rows() == [
            (1, "Midnight title", "B", "High"),
            (2, "Later removed", "Start", "Mid"),
        ]
        assert team_rows.select(
            "page_id",
            "title",
            "class",
            "importance",
        ).rows() == [
            (1, "Midnight title", "B", "High"),
        ]
        assert parent_rows["taskforces"].to_list() == [["Games/Team"], []]
        assert {value["snapshot_date"] for value in references} == {
            "2026-11-02",
        }
        assert {value["boundary_date"] for value in references} == {
            "2026-11-03",
        }
        assert {value["project"] for value in references} == {
            "Games",
        }

    @staticmethod
    def test_catchup_uses_each_report_dates_own_frozen_cohort() -> None:
        """Keep November 2 and 3 populations distinct on November 4."""
        site = OfflineSite("zh", "wikipedia")
        original = _members()
        changed = original.with_columns(
            pl.Series("page_id", [1, 3]),
            pl.Series("page_title", ["Renamed_now", "New_member"]),
            pl.lit("FA").alias("pa_class"),
            pl.lit("Top").alias("pa_importance"),
        )
        settings = replace(
            job.REPORT_SETTINGS,
            project="Games",
            periods=(job.PROJECT_PERIODS[0],),
            task_forces=(rendering.TaskForce("Team", "Team", "team"),),
            task_force_period=job.PROJECT_PERIODS[0],
            project_tag="games",
        )
        now = dt.datetime(2026, 11, 4, 20, tzinfo=dt.UTC)
        context = JobContext(site, now.date(), dry=True, started_at=now)
        text = (
            '<!-- aranami begin="page_views" -->'
            "<!-- report date 2026-11-01 -->"
            '<!-- aranami end="page_views" -->'
        )
        cohorts = []
        build_report = rendering.build_report

        def downloads(
            selected_site: object,
            first: dt.date,
            target: dt.date,
            **_options: object,
        ) -> dt.date:
            """Warm the batch's project cache just like full downloads.

            Returns:
                The healthy requested traffic endpoint.
            """
            pageviews._project_articles(
                selected_site,
                "Games",
                boundary=first + dt.timedelta(days=1),
            )
            return target

        def render(prepared: object, **options: object) -> object:
            """Retain the complete cohort provenance before rendering.

            Returns:
                The ordinary rendered proposal.
            """
            cohorts.append(project_snapshot_references())
            return build_report(prepared, **options)

        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.dict(
                project_data.PROJECT_DATA_TASKFORCES,
                {("zhwiki", "Games"): ("Games/Team",)},
            ),
        ):
            _capture(_DAY, original, original.head(1))
            _capture(_DAY + dt.timedelta(days=1), changed, changed.tail(1))
            with (
                patch.object(projects, "_replica") as live,
                patch.object(
                    pageviews,
                    "aggregate_views",
                    side_effect=_traffic,
                ),
                patch.object(pageviews.PageviewsCache, "load"),
                patch.object(
                    pageviews,
                    "prepare_downloads",
                    side_effect=downloads,
                ),
                patch.object(
                    pageviews,
                    "_site_top_ranks",
                    return_value=pl.DataFrame(
                        schema={
                            "title": pl.String,
                            "start": pl.Date,
                            "stop": pl.Date,
                            "top": pl.Int64,
                        },
                    ),
                ),
                patch.object(
                    job,
                    "read_pages",
                    return_value=[SimpleNamespace(text=text)],
                ),
                patch.object(
                    job.pageviews,
                    "build_report",
                    side_effect=render,
                ),
                project_cycle(now=now, daily=True),
            ):
                job.run(context=context, settings=settings)
                with (
                    patch.object(job, "REPORT_SETTINGS", settings),
                    patch.object(
                        job,
                        "read_destination",
                        return_value=SimpleNamespace(text=text, revision_id=4),
                    ),
                ):
                    _, _, _, pending, _ = job.fetch(site, now)
            live.assert_not_called()
        assert [
            report.result.provenance["observed_at"] for report in pending
        ] == [
            "2026-11-03T00:00:07.000000+00:00",
            "2026-11-04T00:00:07.000000+00:00",
        ]
        assert [
            report.result.tables["source-pages"]["page_id"].to_list()
            for report in pending
        ] == [[1, 2], [1, 3]]
        assert all(
            report.result.tables["rankings"].equals(
                edit.result.tables["rankings"]
            )
            for report, edit in zip(pending, context.edits, strict=True)
        )
        assert [edit.tags[-1] for edit in context.edits] == [
            "2026-11-02",
            "2026-11-03",
        ]
        first, second = [
            edit.result.tables["rankings"] for edit in context.edits
        ]
        assert first.filter(pl.col("project") == "Games")[
            "title"
        ].to_list() == [
            "Later removed",
            "Midnight title",
        ]
        assert second.filter(pl.col("project") == "Games")[
            "title"
        ].to_list() == [
            "New member",
            "Renamed now",
        ]
        assert first.filter(pl.col("project") == "Games/Team")[
            "page_id"
        ].to_list() == [1]
        assert second.filter(pl.col("project") == "Games/Team")[
            "page_id"
        ].to_list() == [3]
        assert [
            {reference["snapshot_date"] for reference in cohort}
            for cohort in cohorts
        ] == [{"2026-11-02"}, {"2026-11-03"}]
