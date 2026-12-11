"""Verify the saved status and log presentation contracts."""

from __future__ import annotations

import datetime as dt
import re
import unittest

from status_fixtures import executions, status_snapshot

from shared.config import routine_configuration
from shared.toolforge.jobs import TALK_REVISIONS
from webservice.pages import (
    render_about,
    render_attribution,
    render_live_status,
    render_monitor,
)
from webservice.presentation import Interface
from webservice.status_view import report_context, status_context, task_name

# Explicit UI column counts and observation values are the contract.
# ruff: file-ignore[magic-value-comparison]


class StatusPresentationTests(unittest.TestCase):  # ruff: ignore[too-many-public-methods]
    """Keep runtime outcomes and unknown observations distinct."""

    def setUp(self) -> None:
        """Create isolated saved observations for this test."""
        self.status = status_snapshot()
        self.now = dt.datetime(2026, 10, 18, 12, 0, 30, tzinfo=dt.UTC)
        self.config = {"version": "1.0.0a1"}

    def context(self, locale: str = "en") -> dict:
        """Return localized context for the saved fixture."""
        return status_context(
            Interface(locale),
            self.status,
            "1.0.0a1",
            self.now,
        )

    def render(self, locale: str = "en", **selection: str) -> str:
        """Render the saved fixture.

        Returns:
            Complete HTML without source access.
        """
        output = render_monitor(
            self.status,
            locale,
            config=self.config,
            now=self.now,
            **selection,
        )
        assert output is not None
        return output

    def test_monitor_has_working_contents_anchors(self) -> None:
        """Link to both sections and their nested headings."""
        for locale in ("en", "zh-hans", "zh-hant"):
            output = self.render(locale)
            for section, headings in (
                ("server-status-heading", ()),
                (
                    "site-reports-heading",
                    ("tool-status-heading", "recent-events"),
                ),
            ):
                assert f'href="#{section}"' in output
                assert f'<h2 id="{section}">' in output
                for identifier in headings:
                    assert f'href="#{identifier}"' in output
                    heading = f'<h3 id="{identifier}" data-heading-link>'
                    assert heading in output
            for identifier in ("dataset-status", "publication-status"):
                assert f'id="{identifier}"' not in output
            assert (
                Interface(locale).text("observability.services") not in output
            )
            for identifier in routine_configuration()["routines"]:
                assert f'id="routine-{identifier}"' in output
                assert f'id="report-details-{identifier}"' in output

    def test_execution_columns_and_result_trigger(self) -> None:
        """Link the three summary columns to the saved execution."""
        output = self.render("zh-hans")
        table = re.search(
            r'<table class="[^\"]*history-table">(.*?)</table>',
            output,
            re.DOTALL,
        )[1]
        headings = re.findall(r'<th scope="col"[^>]*>(.*?)</th>', table)
        assert headings == ["作业开始时间", "内容", "结果"]
        cells = re.findall(
            r"<t[dh][^>]*>(.*?)</t[dh]>",
            table.split("<tbody>")[1],
            re.DOTALL,
        )
        assert "aria-haspopup" not in cells[1]
        assert cells[1] == Interface("zh-hans").text("routine.pageviews")
        assert 'href="/monitor/?run_id=' in cells[2]
        assert "job-stages" not in output
        assert 'datetime="2026-10-18T11:59:47Z"' in cells[0]
        assert "<span>2026-10-18</span> <span>11:59:47</span>" in cells[0]
        assert "2026-10-17" not in table
        assert Interface("zh-hans").text("logs.activity") not in output
        assert (
            Interface("zh-hans").text(
                "reports.report_date",
                date=self.context("zh-hans")["events"][0]["report_date"],
            )
            not in output
        )

    def test_credits_overview_is_a_plain_list(self) -> None:
        """Keep the credits and their license links in a plain list."""
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_about(self.config, locale)
            interface = Interface(locale)
            credit_list = re.search(
                r'<ul class="about-credits">(.*?)</ul>',
                output,
                re.DOTALL,
            )[1]
            items = re.findall(r"<li>(.*?)</li>", credit_list, re.DOTALL)
            assert len(items) == 10
            assert "ui-card" not in credit_list
            project, logo_artwork, *other_items = items
            assert project.startswith(
                f"{interface.text('about.aranami_license_title')} · ",
            )
            assert ">CC0-1.0</a>" in project
            source = (
                "https://commons.wikimedia.org/wiki/"
                "File:Tsunami_by_hokusai_19th_century.jpg"
            )
            assert logo_artwork == (
                f"{interface.text('about.logo_artwork')} · "
                f"{interface.text('about.public_domain')} · "
                f'<a href="{source}">'
                f"{interface.text('about.logo_artwork_title')}</a>"
            )
            original_sources = (
                "https://creativecommons.org/publicdomain/zero/1.0/",
                "https://creativecommons.org/licenses/by-sa/4.0/",
                "/codex-license.html",
                "https://creativecommons.org/licenses/by/4.0/",
                "https://www.mediawiki.org/wiki/Extension:SyntaxHighlight",
                "/newsletter/charts/SourceHanSans.LICENSE",
                "/assets/icons/credits.html",
                "/assets/icons/maintenance/credits.html",
                "https://github.com/shizhao/alertlive",
            )
            for item, target in zip(
                (project, *other_items),
                original_sources,
                strict=True,
            ):
                assert f'href="{target}"' in item
            for name in ("wikicode_colors", "newsletter_chart_fonts"):
                assert interface.text(f"about.{name}") in credit_list
            pygments = (
                "https://github.com/pygments/pygments/blob/master/LICENSE"
            )
            assert f'href="{pygments}"' in credit_list
            for license_name in (
                "GPL-2.0-or-later",
                "BSD-2-Clause",
                "SIL OFL 1.1",
            ):
                assert f">{license_name}</a>" in credit_list

    @staticmethod
    def test_medal_credit_labels_use_rank_numbers() -> None:
        """Keep all six explicitly requested English medal labels."""
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_attribution("/assets/icons/credits.html", locale)
            for rank in range(1, 7):
                assert f'">Rank {rank} medal</a>' in output

    @staticmethod
    def test_all_configured_tasks_have_localized_names() -> None:
        """Resolve collection and report identifiers in every locale."""
        definitions = routine_configuration()
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            names = (*definitions["routines"], *definitions["collections"])
            for name in names:
                assert task_name(interface, name) != name
                assert not task_name(interface, name).startswith("routine.")

    def test_collection_execution_uses_localized_name(self) -> None:
        """Show a localized collection name in execution rows."""
        for task in ("website", TALK_REVISIONS):
            self.status["executions"]["0" * 32].update(
                task_id=task,
                kind="collection",
            )
            for locale in ("en", "zh-hans", "zh-hant"):
                assert self.context(locale)["events"][0]["task"] == Interface(
                    locale,
                ).text(f"routine.{task}")

    def test_execution_stages_are_unordered_and_exact(self) -> None:
        """Preserve stages and original instants in the selected run."""
        output = self.render(run_id="0" * 32)
        assert '<ul class="job-stages">' in output
        assert '<ol class="job-stages">' not in output
        assert 'datetime="2026-10-18T11:59:47Z"' in output
        assert "run_id=" + "0" * 32 in output

    def test_publications_paginate_above_the_smallest_page_size(self) -> None:
        """Keep small publication tables fully visible."""
        target = self.status["publications"]["target"]
        for count in (10, 11):
            self.status["publications"] = {
                str(index): {**target, "title": f"Publication {index}"}
                for index in range(count)
            }
            output = self.render(report="pageviews")
            table = re.search(
                r'<table class="ui-table__table publication-table"([^>]*)>',
                output,
            )
            assert table is not None
            assert ("data-no-pagination" in table[1]) is (count == 10)

    def test_completed_execution_does_not_confirm_publication(self) -> None:
        """Show a successful task beside a failed publication."""
        self.status["publications"]["target"].update(
            outcome="failed",
            revision_id=None,
        )
        context = self.context()
        assert context["events"][0]["result"] == "Completed"
        assert context["publications"][0]["result"] == "Failed"
        assert context["datasets"][0]["state"] == "Current"

    def test_dataset_commit_does_not_replace_source_observation(self) -> None:
        """Keep source observation and commit times separate."""
        dataset = self.context()["datasets"][0]
        assert dataset["observed"]["value"] == "2026-10-18T11:59:50Z"
        assert dataset["committed"]["value"] == "2026-10-18T12:00:00Z"
        assert "September 18" in dataset["coverage"]

    def test_dataset_unknown_dates_stay_unknown(self) -> None:
        """Keep missing source and coverage dates unknown."""
        self.status["datasets"]["pageviews"].update(
            observed_at=None,
            coverage_start=None,
            coverage_end=None,
        )
        dataset = self.context()["datasets"][0]
        assert not dataset["observed"]["known"]
        assert dataset["coverage"] == Interface("en").text("ops.unavailable")

    def test_latest_attempt_preserves_last_confirmed_save(self) -> None:
        """Retain the last confirmed save across later attempts."""
        publication = self.status["publications"]["target"]
        publication.update(
            outcome="unchanged",
            last_confirmed_save_at="2026-10-16T12:00:00Z",
        )
        row = self.context()["publications"][0]
        assert row["result"] == "Unchanged"
        assert row["saved"]["value"] == "2026-10-16T12:00:00Z"

    def test_revision_links_require_confirmed_save(self) -> None:
        """Require a saved outcome before linking a revision."""
        assert "oldid=321" in self.context()["publications"][0]["result"]
        for outcome in (
            "queued",
            "running",
            "failed",
            "deferred",
            "unconfirmed",
            "unchanged",
        ):
            self.status["publications"]["target"]["outcome"] = outcome
            assert "oldid=" not in self.context()["publications"][0]["result"]

    def test_queued_publication_has_no_invented_start(self) -> None:
        """Keep queue registration distinct from actual start."""
        self.status["publications"]["target"].update(
            outcome="queued",
            started_at=None,
            duration_seconds=None,
        )
        row = self.context()["publications"][0]
        assert not row["started"]["known"]
        assert row["duration"] == "—"

    def test_stale_service_keeps_saved_lifecycle_separate(self) -> None:
        """Show heartbeat staleness beside saved lifecycle."""
        self.status["services"]["scheduler"]["freshness"] = "stale"
        context = self.context()
        assert context["services"][0]["state"] == "Running"
        assert context["services"][0]["freshness"] == "Heartbeat stale"
        assert context["footer"]["started"] is None
        assert context["clock_expires"] is None

    def test_footer_uses_the_web_heartbeat_without_a_schedule(self) -> None:
        """Use the web heartbeat even before schedules are available."""
        self.status["services"]["web"] = {
            **self.status["services"].pop("scheduler"),
            "service_id": "web",
            "schedules": {},
        }
        context = self.context()
        assert context["clock_expires"] == "2026-10-18T12:01:30+00:00"
        assert context["footer"]["started"] == "2026-10-16T08:56:00Z"
        self.status["services"]["web"]["lifecycle"] = "stopped"
        assert self.context()["footer"]["started"] is None

    def test_missing_status_is_explicit_without_success(self) -> None:
        """Keep unavailable envelopes free of inferred outcomes."""
        for availability in ("missing", "corrupt", "unreadable"):
            self.status = {"availability": availability}
            context = self.context()
            assert not context["status_available"]
            assert not context["events"]
            assert not context["publications"]
            assert not context["datasets"]
            assert context["server"]["started"] is None
            assert context["server"]["label"] == context["server"]["unknown"]

    def test_history_is_bounded(self) -> None:
        """Retain all records in the rolling seven-day history."""
        self.status["executions"] = executions(25)
        self.status["executions"]["18".zfill(32)]["started_at"] = (
            "2026-10-19T00:00:00Z"
        )
        context = self.context()
        assert len(context["events"]) == 25
        assert context["events"][0]["date"] == "October 19, 2026"

    def test_older_active_execution_remains_visible(self) -> None:
        """Retain active work alongside the recent terminal rows."""
        self.status["executions"] = executions(25)
        active = dict(next(iter(self.status["executions"].values())))
        active.update(
            run_id="f" * 32,
            outcome="running",
            started_at="2026-10-17T00:00:00Z",
            finished_at=None,
            duration_seconds=None,
        )
        self.status["executions"][active["run_id"]] = active
        context = self.context()
        assert len(context["events"]) == 26
        assert context["events"][-1]["run_id"] == active["run_id"]

    def test_running_progress_preserves_unknown_counters(self) -> None:
        """Show observed phases without inventing counters."""
        run = self.status["executions"]["0" * 32]
        run.update(
            outcome="running",
            duration_seconds=None,
            progress={
                "phase": "pageviews_download",
                "current": None,
                "total": 25,
                "report_date": None,
            },
        )
        row = self.context()["events"][0]
        assert "0/25" not in row["progress"]
        assert row["duration"].endswith("…")
        run["progress"]["current"] = 0
        assert "0/25" in self.context()["events"][0]["progress"]

    def test_nonreport_task_and_dataset_names_are_omitted(self) -> None:
        """Keep unrelated telemetry out of on-wiki report content."""
        self.status["executions"]["0" * 32]["task_id"] = (
            "<script>hostile</script>"
        )
        self.status["datasets"]["pageviews"]["name"] = "<b>dataset</b>"
        output = self.render()
        assert "hostile" not in output
        assert "dataset&lt;/b&gt;" not in output

    def report_context(self) -> dict:
        """Return report-only contexts from saved observations."""
        return report_context(
            Interface("en"),
            self.status,
            routine_configuration()["routines"],
            self.now,
        )

    def test_report_history_excludes_collectors_before_limiting(self) -> None:
        """Keep the newest reports even behind many collector runs."""
        collector_runs = executions(25)
        for run in collector_runs.values():
            run.update(
                task_id="website",
                kind="collection",
                started_at="2026-10-19T00:00:00Z",
            )
        report = self.status["executions"]["0" * 32]
        self.status["executions"] = {**collector_runs, "report": report}
        context = self.report_context()
        assert len(context["events"]) == 1
        assert context["events"][0]["task"] == Interface("en").text(
            "routine.pageviews",
        )
        assert "Website collection" not in self.render()

    def test_report_preserves_run_and_publication_outcomes(self) -> None:
        """Keep a completed check distinct from a failed wiki save."""
        attempt = self.status["publications"]["target"]
        attempt["title"] = routine_configuration()["routines"]["pageviews"][
            "pages"
        ]["report"]
        row = next(
            row
            for row in self.report_context()["routines"]
            if row["identifier"] == "pageviews"
        )
        assert row["status"] is None
        assert row["publication"] == "Published 1 edit"
        self.status["executions"]["0" * 32]["updated_count"] = 0
        attempt.update(
            outcome="failed",
            confirmed_edits=0,
            revision_id=None,
            last_confirmed_save_at="2026-10-16T12:00:00Z",
            failure={"failure_reason": "HTTP503"},
        )
        row = next(
            row
            for row in self.report_context()["routines"]
            if row["identifier"] == "pageviews"
        )
        assert row["status"] is None
        assert row["publication"] == "Not published"
        assert any("HTTP 503" in note for note in row["notes"])
        assert "2026-10-16T12:00:00Z" in self.render(report="pageviews")

    def test_old_report_has_an_action_link(self) -> None:
        """Link a report's last run beyond the recent history window."""
        latest = self.status["executions"]["0" * 32]
        latest.update(
            task_id="assessment_log",
            run_id="f" * 32,
            started_at="2026-10-08T12:00:00Z",
            finished_at="2026-10-08T12:00:13Z",
        )
        runs = executions(25)
        for run in runs.values():
            run["started_at"] = "2026-10-19T00:00:00Z"
        self.status["executions"] = {**runs, latest["run_id"]: latest}
        context = self.report_context()
        assert len(context["events"]) == 25
        output = self.render(report="assessment_log")
        stages = re.search(
            r'<ul class="job-stages">(.*?)</ul>',
            output,
            re.DOTALL,
        )[1]
        assert "</time> · " not in stages
        assert re.search(r"</time>\s+[^<]", stages)
        assert "run_id=" + "f" * 32 in output

    def test_report_schedule_requires_current_scheduler(self) -> None:
        """Show only actual future checks from a current scheduler."""
        row = next(
            row
            for row in self.report_context()["routines"]
            if row["identifier"] == "pageviews"
        )
        assert row["schedule"]["time"]["value"] == "2026-10-18T19:00:00Z"
        self.status["services"]["scheduler"]["freshness"] = "stale"
        row = next(
            row
            for row in self.report_context()["routines"]
            if row["identifier"] == "pageviews"
        )
        assert not row["schedule"]["time"]["known"]
        assert row["schedule"]["label"] == Interface("en").text(
            "ops.schedule_stale",
        )

    def test_new_pages_uses_observed_eligible_schedule(self) -> None:
        """Distinguish confirmed coverage from the next eligible run."""
        self.now = dt.datetime(2026, 11, 28, 0, 35, tzinfo=dt.UTC)
        run = self.status["executions"]["0" * 32]
        run.update(
            task_id="new_pages",
            started_at="2026-11-28T00:00:00Z",
            finished_at="2026-11-28T00:03:00Z",
        )
        for outcome, report_date, next_at in (
            ("succeeded", "2026-11-27", "2026-11-29T00:00:00Z"),
            ("failed", None, "2026-11-28T01:00:00Z"),
        ):
            with self.subTest(outcome=outcome):
                run.update(outcome=outcome, report_date=report_date)
                self.status["toolforge_schedules"] = {
                    "services": {},
                    "collections": {},
                    "routines": {"new_pages": {"next_run_at": next_at}},
                }
                for locale in ("zh-hans", "zh-hant"):
                    _, _, routine = self.render(locale).partition(
                        'id="routine-new_pages"',
                    )
                    row = routine.split("</li>", 1)[0]
                    assert (
                        f"<dt>{Interface(locale).text('reports.next_execution')}</dt>"
                        in row
                    )
                    assert f'datetime="{next_at}"' in row
                    assert 'datetime="2026-11-28T00:03:00Z"' in row
                    assert ("2026年11月27日" in row) == bool(report_date)

    def test_grouped_report_links_destinations(self) -> None:
        """Group linked destinations beneath their report name."""
        for locale in ("en", "zh-hans", "zh-hant"):
            output = self.render(locale)
            for identifier, labels in (
                ("assessment_lists", "abcdef"),
                ("enwp_key_articles", "ab"),
            ):
                destinations = re.search(
                    rf'<h4 id="routine-{identifier}-heading">.*?</h4>\s*'
                    r'<ul class="routine-targets" role="list">(.*?)</ul>',
                    output,
                    re.DOTALL,
                )[1]
                assert destinations.count("aria-label=") == len(labels)
                assert re.findall(r"<a[^>]*>(.*?)</a>", destinations) == list(
                    labels,
                )

    def test_daily_no_edit_check_confirms_report_coverage(self) -> None:
        """Confirm daily coverage when no wiki edit was needed."""
        self.status["executions"]["0" * 32]["updated_count"] = 0
        self.status["publications"]["target"].update(
            title=routine_configuration()["routines"]["pageviews"]["pages"][
                "report"
            ],
            outcome="unchanged",
            confirmed_edits=0,
            revision_id=None,
        )
        for locale in ("en", "zh-hans", "zh-hant"):
            output = self.render(locale)
            row = next(
                item
                for item in report_context(
                    Interface(locale),
                    self.status,
                    routine_configuration()["routines"],
                    self.now,
                )["routines"]
                if item["identifier"] == "pageviews"
            )
            expected = Interface(locale).date("2026-10-17")
            assert row["coverage"] == expected
            assert row["publication"] == Interface(locale).text(
                "reports.outcome.unchanged"
            )
            assert expected in output
            assert row["observed"]["label"] == "2026-10-18 12:00:00"

    def test_hourly_run_time_does_not_imply_data_coverage(self) -> None:
        """Distinguish the completed DYK check from the data cutoff."""
        run = self.status["executions"]["0" * 32]
        run.update(task_id="dyks", updated_count=0, report_date=None)
        self.status["publications"].clear()
        row = next(
            item
            for item in self.report_context()["routines"]
            if item["identifier"] == "dyks"
        )
        assert row["coverage"] is None
        assert row["observed"]["value"] == run["finished_at"]
        assert row["publication"] == "No confirmed edits"

    def test_history_status_links_have_plain_text_details(self) -> None:
        """Keep edit counts and failure reasons outside the links."""
        runs = executions(5)
        runs[f"{1:032x}"]["updated_count"] = 0
        runs[f"{2:032x}"]["updated_count"] = 1234
        runs[f"{3:032x}"]["updated_count"] = None
        runs[f"{4:032x}"].update(
            task_id="pexbot",
            outcome="failed",
            updated_count=None,
            failure={"failure_reason": "HTTP503"},
        )
        self.status["executions"] = runs
        for locale, completed, failed, suffixes in (
            (
                "en",
                "Completed",
                "Failed",
                (
                    " (1 edit)",
                    " (0 confirmed edits)",
                    " (1\N{THIN SPACE}234 edits)",
                    " Edit count unknown",
                    " External service unavailable (HTTP 503)",
                ),
            ),
            (
                "zh-hans",
                "完成",
                "失败",
                (
                    "\uff081笔编辑\uff09",
                    "\uff08确认 0 次编辑\uff09",
                    "\uff081\N{THIN SPACE}234笔编辑\uff09",
                    " 编辑次数未知",
                    " 外部服务不可用\uff08HTTP 503\uff09",
                ),
            ),
            (
                "zh-hant",
                "完成",
                "失敗",
                (
                    "\uff081筆編輯\uff09",
                    "\uff08確認 0 次編輯\uff09",
                    "\uff081\N{THIN SPACE}234筆編輯\uff09",
                    " 編輯次數未知",
                    " 外部服務無法使用\uff08HTTP 503\uff09",
                ),
            ),
        ):
            output = self.render(locale)
            for index, suffix in enumerate(suffixes):
                run_id = f"{index:032x}"
                match = re.search(
                    rf'<tr data-key="job-history-{run_id}">.*?'
                    r"<td><strong>([^<]+)</strong>"
                    r'<span class="operation-note">([^<]+)</span>\s*'
                    rf'<div><a id="job-history-{run_id}" '
                    rf'href="[^"]*run_id={run_id}[^"]*"[^>]*>'
                    + Interface(locale).text("reports.view_run")
                    + "</a>",
                    output,
                    flags=re.DOTALL,
                )
                assert match
                assert match.groups() == (
                    failed if index == 4 else completed,
                    suffix,
                )

    def test_active_report_preserves_prior_confirmed_coverage(self) -> None:
        """Show active work beside the previous completed report."""
        prior = self.status["executions"]["0" * 32]
        active = {
            **prior,
            "run_id": "f" * 32,
            "outcome": "running",
            "started_at": "2026-10-18T12:00:20Z",
            "finished_at": None,
            "progress": {
                "phase": "pageviews_aggregate",
                "current": 2,
                "total": 10,
                "report_date": None,
            },
            "report_date": None,
        }
        self.status["executions"][active["run_id"]] = active
        row = next(
            item
            for item in self.report_context()["routines"]
            if item["identifier"] == "pageviews"
        )
        assert row["status"] == "Run in progress"
        assert "Calculating rankings, 2/10" in row["notes"]
        assert row["coverage"] == "October 17, 2026"
        assert row["previous_coverage"]
        assert row["observed"]["label"] == "2026-10-18 12:00:20"
        output = self.render("zh-hans")
        assert "计算排名\uff0c2/10" in output
        assert "执行开始" in output

    def test_failed_report_keeps_failure_and_prior_coverage(self) -> None:
        """Expose the latest failure beside prior confirmed coverage."""
        prior = self.status["executions"]["0" * 32]
        for outcome in ("failed", "deferred", "interrupted"):
            with self.subTest(outcome=outcome):
                failed = {
                    **prior,
                    "run_id": "f" * 32,
                    "outcome": outcome,
                    "started_at": "2026-10-18T12:00:20Z",
                    "finished_at": "2026-10-18T12:00:25Z",
                    "report_date": None,
                }
                self.status["executions"][failed["run_id"]] = failed
                row = next(
                    item
                    for item in self.report_context()["routines"]
                    if item["identifier"] == "pageviews"
                )
                assert row["status"] == Interface("en").text(
                    f"reports.outcome.{outcome}",
                )
                assert row["coverage"] == "October 17, 2026"
                assert row["previous_coverage"]
                output = self.render()
                assert f">{row['status']}</span>" in output
                assert "Last confirmed data cutoff" in output
                assert row["coverage"] + " (UTC)" in output

    def test_deferred_report_shows_attempted_date_and_safe_cause(self) -> None:
        """Show the deferred date separately from prior coverage."""
        prior = self.status["executions"]["0" * 32]
        run = {
            **prior,
            "run_id": "f" * 32,
            "outcome": "deferred",
            "started_at": "2026-10-18T12:00:20Z",
            "finished_at": "2026-10-18T12:00:25Z",
            "report_date": None,
            "failure": {
                "failure_reason": "HTTP503",
                "failure_date": "2026-10-18",
            },
        }
        self.status["executions"][run["run_id"]] = run
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                interface = Interface(locale)
                row = next(
                    item
                    for item in report_context(
                        interface,
                        self.status,
                        routine_configuration()["routines"],
                        self.now,
                    )["routines"]
                    if item["identifier"] == "pageviews"
                )
                date_label = interface.text(
                    "reports.attempted_date",
                    date=interface.date("2026-10-18"),
                )
                assert date_label in row["notes"]
                assert any("503" in note for note in row["notes"])
                assert row["coverage"] == interface.date("2026-10-17")
                assert row["previous_coverage"]
                output = self.render(locale)
                assert date_label in output
                assert "HTTP 503" in output

        run["report_date"] = "2026-10-18"
        run["failure"]["failure_date"] = "2026-10-19"
        row = next(
            item
            for item in self.report_context()["routines"]
            if item["identifier"] == "pageviews"
        )
        assert row["coverage"] == "October 17, 2026"
        assert any("October 19, 2026" in note for note in row["notes"])

    def test_running_source_details_include_scope(self) -> None:
        """Render recorded source scope only in the selected details."""
        run = self.status["executions"]["0" * 32]
        source = {
            "provider": "replica",
            "dataset": "project_membership",
            "wiki": "zhwiki",
            "target": "电子游戏 <script>",
            "date": "2026-10-17",
        }
        run.update(
            outcome="running",
            progress={"phase": "source_read", "source": source},
            finished_at=None,
        )
        run["stages"].append({
            "kind": "source_read",
            "time": "2026-10-18T12:00:20Z",
            "title": "",
            "source": source,
        })
        summary = self.render("zh-hans")
        assert "电子游戏 &lt;script&gt;" not in summary
        assert "读取源数据" in summary
        output = self.render("zh-hans", report="pageviews")
        assert "从Wiki Replicas查询zhwiki" in output
        assert "电子游戏 &lt;script&gt;" in output
        assert "电子游戏 <script>" not in output

    def test_destination_check_and_save_have_distinct_actions(self) -> None:
        """Distinguish destination checks and submissions from reads."""
        run = self.status["executions"]["0" * 32]
        source = {
            "provider": "mediawiki",
            "dataset": "page_text",
            "wiki": "zhwiki",
            "target": "WikiProject:电子游戏/热门条目",
            "date": "",
        }
        for phase, expected in (
            ("checking", "正在检查「"),
            ("saving", "正在提交「"),
        ):
            with self.subTest(phase=phase):
                run.update(
                    outcome="running",
                    progress={"phase": phase, "source": source},
                    finished_at=None,
                    stages=[
                        {
                            "kind": phase,
                            "time": "2026-10-18T12:00:20Z",
                            "title": "",
                            "source": source,
                        },
                    ],
                )
                row = self.context("zh-hans")["events"][0]
                assert row["stages"][0]["label"].startswith(expected)
                assert row["progress"].startswith(expected)
                assert "正在从" not in row["stages"][0]["label"]
                assert expected in self.render("zh-hans", run_id=run["run_id"])

    def test_missing_report_observations_stay_unknown(self) -> None:
        """Keep destinations and preserve unknown checks and saves."""
        self.status = {"availability": "missing"}
        context = self.report_context()
        assert len(context["routines"]) == 7
        for row in context["routines"]:
            assert not row["notes"]
            assert row["coverage"] is None
            assert not row["schedule"]["time"]["known"]
            assert row["targets"]
        assert "No record" in self.render()

    def test_failure_descriptions_do_not_expose_unknown_details(self) -> None:
        """Keep unknown diagnostic details out of public status."""
        self.status["executions"]["0" * 32].update(
            outcome="failed",
            failure={"failure_reason": "secret token diagnostic"},
        )
        assert "secret token diagnostic" not in self.render()

    def test_live_fragment_keeps_atomic_regions(self) -> None:
        """Keep all complete live regions in one response."""
        output = render_live_status(self.status, self.config, "en", self.now)
        for identifier in ("tool-status", "live-uptime", "live-server-status"):
            assert output.count(f'id="{identifier}"') == 1

    def test_about_contains_the_introduction_and_live_footer(self) -> None:
        """Keep About focused on the introduction and credits."""
        output = render_about(
            self.config,
            "zh-hans",
            status=self.status,
            now=self.now,
        )
        assert "半自动更新站内报告\uff0c兼提供分析展示面板。" in output
        assert 'id="server-runtime"' not in output
        assert 'id="credits"' in output
        assert 'id="live-uptime"' in output


if __name__ == "__main__":
    unittest.main()
