"""Verify zhwiki PexBot configuration and delegated refreshes."""

# Retain the standard unittest runner and inspect the transport seam.
# ruff: file-ignore[private-member-access, pytest-unittest-raises-assertion]

import datetime as dt
import json
from contextlib import nullcontext
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override
from unittest import TestCase
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import polars as pl
from pywikibot.site import BaseSite, Namespace

from data.reports import ReportResult
from data.runtime.status import read_status
from runtime.reporting import JobContext, pexbot as job
from shared.support.cache import cache_key
from tasks.zhwiki import pexbot as service


class _OfflineSite(BaseSite):
    """Supply deterministic title normalization without API calls."""

    @override
    def dbName(self) -> str:
        """Return the Chinese Wikipedia database identifier.

        Returns:
            The database name supplied by a real Chinese Wikipedia site.
        """
        return "zhwiki"

    @staticmethod
    def _build_namespaces() -> dict[int, Namespace]:
        """Build localized project namespace metadata.

        Returns:
            Built-in namespaces with a Chinese Wikipedia alias.
        """
        namespaces = Namespace.builtin_namespaces()
        namespaces[Namespace.PROJECT] = Namespace(
            Namespace.PROJECT,
            canonical_name="Wikipedia",
            custom_name="维基百科",
            aliases=["WP"],
            case="first-letter",
        )
        return namespaces

    @staticmethod
    def encodings() -> tuple[str, ...]:
        """Return the local title encoding.

        Returns:
            UTF-8 as the only encoding to attempt.
        """
        return ("utf-8",)

    def namespace(
        self,
        number: int,
        *,
        all_ns: bool = False,
    ) -> str | Namespace:
        """Return the localized namespace name or metadata.

        Args:
            number: Namespace identifier to resolve.
            all_ns: Whether to return metadata instead of its name.

        Returns:
            Preferred namespace name or its complete metadata.
        """
        namespace = self.namespaces[number]
        return namespace if all_ns else namespace[0]


def _site(database: str = "zhwiki") -> Mock:
    """Build a minimal site identity for job transport tests.

    Args:
        database: Wiki database identifier accepted by the site guard.

    Returns:
        Mock site whose database name is explicitly configured.
    """
    site = Mock()
    site.dbName.return_value = database
    return site


class TestSubscriptionScopes(TestCase):
    """Verify configurable roots and site-aware namespace boundaries."""

    @staticmethod
    def test_multiple_prefixes_normalize_aliases_and_match_boundaries() -> (
        None
    ):
        """Select exact roots and subpages while excluding siblings."""
        site = _OfflineSite("zh", "wikipedia")
        members = pl.DataFrame({
            "page_namespace": [4, 4, 4, 4, 2, 2],
            "page_title": [
                "Report_root",
                "Report_root/One",
                "Report_rootTwo",
                "Unselected",
                "Other/Child",
                "Other",
            ],
        })
        with patch.object(service, "category_members", return_value=members):
            titles = service.subscribed_titles(
                site,
                ["WP:Report root", "User:Other/"],
            )
        assert titles == [
            "User:Other/Child",
            "维基百科:Report root",
            "维基百科:Report root/One",
        ]

    @staticmethod
    def test_empty_prefixes_disable_selection_without_querying() -> None:
        """Treat an empty allowed list as disabled PexBot work."""
        with (
            patch.object(service, "category_members") as query,
            patch.object(service.pywikibot, "Page") as page,
        ):
            assert service.subscribed_titles(_site(), []) == []
        query.assert_not_called()
        page.assert_not_called()

    def test_other_wikis_fail_before_category_query(self) -> None:
        """Reject English Wikipedia and Chinese sister projects."""
        for database in ("enwiki", "zhwikisource"):
            with (
                self.subTest(database=database),
                patch.object(service, "category_members") as query,
                self.assertRaises(ValueError),
            ):
                service.subscribed_titles(_site(database), ["Wikipedia:X"])
            query.assert_not_called()

    def test_empty_scope_and_bare_string_are_rejected(self) -> None:
        """Reject malformed scopes before querying members."""
        with patch.object(service, "category_members") as query:
            with self.assertRaises(ValueError):
                service.subscribed_titles(_site(), [" "])
            with self.assertRaises(TypeError):
                service.subscribed_titles(_site(), "Wikipedia:Report")
        query.assert_not_called()


class TestPexbotEvents(TestCase):
    """Verify event decoding and explicit completion requirements."""

    @staticmethod
    def test_backend_interprets_history_and_stream_outcomes() -> None:
        """Prepare source evidence without delegated writes."""
        site = _site()
        checked_at = dt.datetime(2026, 10, 20, 0, 5, tzinfo=dt.UTC)
        observed = checked_at - dt.timedelta(minutes=3)
        with (
            patch.object(
                service,
                "selected_base",
                return_value=Mock(observed_at=observed),
            ),
            patch.object(
                service,
                "edited_by_between",
                return_value=True,
            ) as read,
            patch.object(job.urllib.request, "urlopen") as request,
        ):
            report = service.prepare_report(site, "Report", checked_at)
        assert report == service.PexBotReport(
            "Report",
            checked_at,
            already_updated=True,
            observed_at=observed,
        )
        result = job.action_result(report, wiki=site.dbName(), endpoint="/")
        assert result.provenance["observed_at"] == observed.isoformat()
        assert result.tables["actions"].item(0, "checked_at") == (
            checked_at.isoformat()
        )
        read.assert_called_once_with(
            site,
            "Report",
            user="PexBot",
            since=checked_at - dt.timedelta(hours=24),
            until=checked_at,
        )
        request.assert_not_called()
        assert service.StreamEvent("error-query").failed
        assert service.StreamEvent("failed-save").failed
        assert service.StreamEvent("end").complete
        assert not service.StreamEvent("query-executed").failed
        assert not service.StreamEvent("step").complete

    @staticmethod
    def test_nondata_lines_and_progress_arguments() -> None:
        """Ignore SSE framing and preserve valid progress data."""
        assert service.parse_event(": heartbeat") is None
        assert service.parse_event("event: message") is None
        assert service.parse_event("data:") is None
        assert service.parse_event(
            'data: {"code":"step","args":["中文",2]}',
        ) == (service.StreamEvent("step", ("中文", 2)))
        assert service.parse_event('data: {"code":"step","args":"one"}') == (
            service.StreamEvent("step", ("one",))
        )

    def test_invalid_event_payloads_are_rejected(self) -> None:
        """Do not interpret invalid server data as completed work."""
        for line in ("data: []", 'data: {"code":1}'):
            with self.subTest(line=line), self.assertRaises(TypeError):
                service.parse_event(line)
        with self.assertRaises(json.JSONDecodeError):
            service.parse_event("data: not json")

    @staticmethod
    def test_refresh_encodes_title_and_requires_successful_end() -> None:
        """Send one scoped refresh and close its completed response."""
        response = BytesIO(b'data: {"code":"step"}\n\ndata: {"code":"end"}\n')
        with patch.object(
            job.urllib.request,
            "urlopen",
            return_value=response,
        ) as request:
            job._refresh(_site(), "Wikipedia:Report name/C++")
        prepared = request.call_args.args[0]
        parsed = urlparse(prepared.full_url)
        assert parsed.netloc == "pexbot.toolforge.org"
        assert parsed.path == "/database-report/stream"
        assert parse_qs(parsed.query) == {
            "page": ["Wikipedia:Report_name/C++"],
        }
        assert prepared.get_header("Accept") == "text/event-stream"
        assert response.closed

    def test_errors_and_incomplete_streams_fail(self) -> None:
        """Reject errors and streams missing the completion event."""
        for body in (
            b'data: {"code":"error-query"}\ndata: {"code":"end"}\n',
            b'data: {"code":"step"}\n',
        ):
            response = BytesIO(body)
            with (
                self.subTest(body=body),
                patch.object(
                    job.urllib.request,
                    "urlopen",
                    return_value=response,
                ),
                self.assertRaises(RuntimeError),
            ):
                job._refresh(_site(), "Wikipedia:Report")
            assert response.closed

    def test_refresh_logs_only_present_event_arguments(self) -> None:
        """Use readable sentences instead of raw event payloads."""
        response = BytesIO(
            b'data: {"code":"shutoff-checked"}\n'
            b'data: {"code":"started","args":[]}\n'
            b'data: {"code":"step","args":["queries",2]}\n'
            b'data: {"code":"end"}\n',
        )
        with (
            patch.object(job.urllib.request, "urlopen", return_value=response),
            self.assertLogs(job._LOGGER, level="INFO") as logs,
        ):
            job._refresh(_site(), "Wikipedia:Report")
        assert [record.getMessage() for record in logs.records] == [
            "PexBot Wikipedia:Report: safety check passed.",
            "PexBot Wikipedia:Report: refresh started.",
            "PexBot Wikipedia:Report: refresh progress received.",
            (
                "PexBot Wikipedia:Report: refresh completed; "
                "edit count is unconfirmed."
            ),
        ]

    def test_refresh_omits_query_text_and_event_payloads(self) -> None:
        """Keep SQL and structured arguments out of diagnostics."""
        sql = "\nWITH recent_project_pages AS (\n" + "SELECT page_id;\n" * 300
        events = [
            {"code": "query-executing", "args": [sql]},
            {"code": "query-executed", "args": ["1.25 seconds", 42]},
            {"code": "end"},
        ]
        body = "".join(f"data: {json.dumps(event)}\n" for event in events)
        response = BytesIO(body.encode())
        with (
            patch.object(
                job.urllib.request,
                "urlopen",
                return_value=response,
            ) as request,
            self.assertLogs(job._LOGGER, level="INFO") as logs,
        ):
            job._refresh(_site(), "Wikipedia:Report name/C++")
        assert [record.getMessage() for record in logs.records] == [
            "PexBot Wikipedia:Report name/C++: running a database query.",
            "PexBot Wikipedia:Report name/C++: database query completed.",
            (
                "PexBot Wikipedia:Report name/C++: refresh completed; "
                "edit count is unconfirmed."
            ),
        ]
        assert "SELECT" not in "\n".join(logs.output)
        prepared = request.call_args.args[0]
        assert parse_qs(urlparse(prepared.full_url).query) == {
            "page": ["Wikipedia:Report_name/C++"],
        }
        assert prepared.get_header("Accept") == "text/event-stream"
        assert response.closed

    def test_refresh_rejects_other_wiki_without_request(self) -> None:
        """Validate the site at the publication transport boundary."""
        with (
            patch.object(job.urllib.request, "urlopen") as request,
            self.assertRaises(ValueError),
        ):
            job._refresh(_site("enwiki"), "Wikipedia:Report")
        request.assert_not_called()


class TestPexbotJob(TestCase):
    """Verify configuration, overrides, dry runs, and failures."""

    @override
    def setUp(self) -> None:
        """Default to offline history without a matching edit."""
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch("pathlib.Path.cwd", return_value=Path(directory)),
        )
        history = patch.object(
            service,
            "edited_by_between",
            return_value=False,
        )
        history.start()
        self.addCleanup(history.stop)

    @staticmethod
    def test_action_store_keeps_only_latest_generation() -> None:
        """Replace receipts without retaining predecessors."""
        store = service.action_store()
        key = cache_key("pexbot", "zhwiki", "Wikipedia:Report")
        bundles = [
            store.write(
                key,
                ReportResult("pexbot", {}),
                "",
                run_id=f"{index:032x}",
                started_at=dt.datetime(2026, 10, index, tzinfo=dt.UTC),
                target={"site": "zhwiki", "title": "Wikipedia:Report"},
            )
            for index in (1, 2, 3)
        ]
        assert [bundle.path.exists() for bundle in bundles] == [
            False,
            False,
            True,
        ]
        assert store.read(key).path == bundles[-1].path
        assert store.read(key, previous=True) is None
        assert len(list((store.root / key).glob("*/manifest.json"))) == 1

    @staticmethod
    def test_backend_retains_action_before_delegated_publication() -> None:
        """Persist complete metadata before delegated publication."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        title = "WikiProject:电子游戏/数据库报告/列表"
        key = cache_key("pexbot", context.site.dbName(), title)
        observations = []

        def inspect_saved_action(_site: object, _title: str) -> None:
            """Observe retained facts before the external write."""
            directory = Path.cwd() / "state" / "pexbot" / key
            selected = json.loads((directory / "latest.json").read_text())
            generation = directory / selected["latest"]
            manifest = json.loads((generation / "manifest.json").read_text())
            assert generation.relative_to(Path.cwd()).as_posix().isascii()
            assert manifest["target"] == {"site": "zhwiki", "title": title}
            observations.append(manifest["publication"]["state"])
            assert manifest["calculation"] == "complete"
            assert (generation / "actions.parquet").is_file()

        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(job, "subscribed_titles", return_value=[title]),
            patch.object(job, "_refresh", side_effect=inspect_saved_action),
        ):
            job.run(context=context)
        assert observations == ["unconfirmed"]
        saved = service.action_store().read(key)
        assert saved is not None
        assert saved.manifest["publication"]["state"] == "delegated"
        assert saved.manifest["publication"]["confirmed_edits"] is None
        assert not (Path.cwd() / "reports").exists()

    @staticmethod
    def test_retry_migrates_and_reuses_completed_delegation() -> None:
        """Keep successful delegations across retries."""
        site = _site()
        title = "WikiProject:电子游戏/数据库报告/列表"
        key = cache_key("pexbot", site.dbName(), title)
        start = dt.datetime(2026, 10, 3, tzinfo=dt.UTC)
        with (
            patch.object(job, "subscribed_titles", return_value=[title]),
            patch.object(job, "_refresh") as refresh,
            patch.object(job, "_utc_now", return_value=start) as clock,
            patch.object(job, "job_run") as execute,
        ):
            execute.return_value = nullcontext(
                JobContext(site, start.date(), dry=False),
            )
            job.run()
            refresh.assert_called_once_with(site, title)
            refresh.reset_mock()
            old = Path.cwd() / "cache" / "pexbot" / key
            old.parent.mkdir(parents=True, exist_ok=True)
            service.action_store().data_path(key).rename(old)
            clock.return_value = start + dt.timedelta(hours=1)
            with patch.object(JobContext, "finish_report") as finish:
                job.run()
            refresh.assert_not_called()
            finish.assert_called_once_with(
                title, "unchanged", confirmed_edits=0
            )
            assert not old.exists()
            assert service.action_store().read(key) is not None
            clock.return_value = start + dt.timedelta(days=1)
            execute.return_value = nullcontext(
                JobContext(site, clock.return_value.date(), dry=False),
            )
            job.run()
            refresh.assert_called_once_with(site, title)

    def test_individual_timings_include_request_completion_not_cooldown(
        self,
    ) -> None:
        """Measure history and requests through their outcomes."""
        for fail_first in (False, True):
            with self.subTest(fail_first=fail_first):
                self._check_individual_timings(fail_first=fail_first)

    def _check_individual_timings(self, *, fail_first: bool) -> None:
        """Check request timing through success or failure.

        Args:
            fail_first: Whether the first delegated request raises.
        """
        elapsed = [0.0]
        started = dt.datetime(2026, 10, 24, tzinfo=dt.UTC)
        context = JobContext(_site(), started.date(), dry=False)

        def select(*_args: object) -> list[str]:
            """Spend seven seconds discovering subscribed reports.

            Returns:
                The two subscribed test destinations.
            """
            elapsed[0] += 7
            return ["A", "B"]

        def history(_site: object, title: str, **_kwargs: object) -> bool:
            """Simulate separate history reads before publication.

            Returns:
                False because both reports need a delegated request.
            """
            elapsed[0] += 2 if title == "A" else 4
            return False

        def refresh(_site: object, title: str) -> None:
            """Keep the attempt running until the request completes.

            Raises:
                HTTPError: The first request fails in one case.
            """
            records = read_status(Path.cwd())["publications"].values()
            current = next(row for row in records if row["title"] == title)
            assert current["outcome"] == "running"
            assert current["finished_at"] is None
            if title == "A":
                waiting = next(row for row in records if row["title"] == "B")
                assert waiting["outcome"] == "queued"
                assert waiting["duration_seconds"] is None
                assert waiting["finished_at"] is None
            elapsed[0] += 3 if title == "A" else 5
            if title == "A" and fail_first:
                url = "https://example.test/private"
                raise HTTPError(
                    url,
                    503,
                    "secret",
                    {},
                    None,
                )

        def cooldown(seconds: float) -> None:
            """Advance time without performing an actual sleep."""
            elapsed[0] += seconds
            records = read_status(Path.cwd())["publications"].values()
            waiting = next(row for row in records if row["title"] == "B")
            assert waiting["outcome"] == "queued"
            assert waiting["duration_seconds"] is None

        with (
            TemporaryDirectory() as temporary,
            patch("pathlib.Path.cwd", return_value=Path(temporary)),
            patch(
                "runtime.observability.execution.perf_counter",
                side_effect=lambda: elapsed[0],
            ),
            patch(
                "runtime.reporting.publication_status.perf_counter",
                side_effect=lambda: elapsed[0],
            ),
            patch(
                "runtime.reporting.publication_status.utc_now",
                side_effect=lambda: (
                    started + dt.timedelta(seconds=elapsed[0])
                ).isoformat(timespec="microseconds"),
            ),
            patch.object(job, "subscribed_titles", side_effect=select),
            patch.object(service, "edited_by_between", side_effect=history),
            patch.object(job, "_refresh", side_effect=refresh),
            patch.object(job.time, "sleep", side_effect=cooldown) as pause,
            self.assertLogs("runtime.observability.execution", level="INFO"),
            self.assertLogs(job._LOGGER, level="INFO"),
        ):
            with (
                self.assertRaises(ExceptionGroup)
                if fail_first
                else nullcontext()
            ):
                job.run(context=context)
            records = {
                row["title"]: row
                for row in read_status(Path(temporary))[
                    "publications"
                ].values()
            }
        pause.assert_called_once_with(15)
        assert [
            records[title]["duration_seconds"] for title in ("A", "B")
        ] == [5, 9]
        assert records["A"]["outcome"] == (
            "failed" if fail_first else "unconfirmed"
        )
        assert records["B"]["outcome"] == "unconfirmed"
        if fail_first:
            assert (
                records["A"]["failure"]["failure_reason"],
                context.tasks[0].failure_reason,
            ) == ("HTTP503", "HTTP503")
        assert all(row["confirmed_edits"] is None for row in records.values())
        assert records["A"]["started_at"] == "2026-10-24T00:00:07.000000+00:00"
        assert (
            records["A"]["finished_at"] == "2026-10-24T00:00:12.000000+00:00"
        )
        assert records["B"]["started_at"] == "2026-10-24T00:00:27.000000+00:00"
        assert (
            records["B"]["finished_at"] == "2026-10-24T00:00:36.000000+00:00"
        )
        expected_total = 36
        assert context.tasks[0].elapsed_seconds == expected_total
        assert context.tasks[0].updated is None

    @staticmethod
    def test_dry_run_reads_source_defaults_without_refreshing() -> None:
        """Use configured defaults and record proposed actions."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=True)
        configured = ("Wikipedia:Custom", "User:Another/")
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.dict(
                job.TASK_DEFINITIONS,
                pexbot=replace(
                    job.TASK_DEFINITIONS["pexbot"],
                    prefixes=configured,
                ),
            ),
            patch.object(
                job,
                "subscribed_titles",
                return_value=["Target", "Another target"],
            ) as select,
            patch.object(job, "_refresh") as refresh,
            patch.object(job.time, "sleep") as pause,
        ):
            job.run(context=context)
        select.assert_called_once_with(context.site, configured)
        refresh.assert_not_called()
        pause.assert_not_called()
        assert "Target" in context.notes[0]
        assert "Another target" in context.notes[1]
        key = cache_key("pexbot", context.site.dbName(), "Target")
        preview = service.action_store(dry=True).read(key)
        assert preview is not None
        assert preview.path.is_relative_to(Path.cwd() / "dry-run/cache/pexbot")
        assert preview.manifest["publication"]["state"] == "preview"
        assert service.action_store().read(key) is None
        assert not (Path.cwd() / "reports").exists()
        assert not (Path.cwd() / "dry-run/reports").exists()

    @staticmethod
    def test_explicit_prefix_override_including_disable() -> None:
        """Honor an explicit empty list instead of source defaults."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(job, "_refresh") as refresh,
            patch.object(job.time, "sleep") as pause,
            patch.object(service, "category_members") as query,
        ):
            job.run(context=context, prefixes=[])
        refresh.assert_not_called()
        pause.assert_not_called()
        query.assert_not_called()

    @staticmethod
    def test_live_refreshes_pause_between_completed_requests() -> None:
        """Pause after completion before each next request only."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        sequence = Mock()
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(
                job,
                "subscribed_titles",
                return_value=["A", "B", "C"],
            ),
            patch.object(job, "_refresh") as refresh,
            patch.object(job.time, "sleep") as pause,
        ):
            sequence.attach_mock(refresh, "refresh")
            sequence.attach_mock(pause, "pause")
            job.run(context=context, prefixes=["Wikipedia:Custom"])
        assert sequence.mock_calls == [
            call.refresh(context.site, "A"),
            call.pause(15),
            call.refresh(context.site, "B"),
            call.pause(15),
            call.refresh(context.site, "C"),
        ]

    def test_empty_and_single_report_batches_never_pause(self) -> None:
        """Avoid a cooldown when no subsequent refresh is selected."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        for titles in ([], ["A"]):
            with (
                self.subTest(titles=titles),
                patch.object(
                    job,
                    "job_run",
                    return_value=nullcontext(context),
                ),
                patch.object(job, "subscribed_titles", return_value=titles),
                patch.object(job, "_refresh") as refresh,
                patch.object(job.time, "sleep") as pause,
            ):
                job.run(context=context, prefixes=["Wikipedia:Custom"])
            pause.assert_not_called()
            assert refresh.call_args_list == [
                call(context.site, title) for title in titles
            ]

    def test_failed_report_does_not_skip_remaining_reports(self) -> None:
        """Continue other refreshes and report aggregate failure."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        sequence = Mock()
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(job, "subscribed_titles", return_value=["A", "B"]),
            patch.object(
                job,
                "_refresh",
                side_effect=[RuntimeError("failed"), None],
            ) as refresh,
            patch.object(job.time, "sleep") as pause,
            self.assertLogs(job._LOGGER, level="ERROR"),
            self.assertRaises(ExceptionGroup),
        ):
            sequence.attach_mock(refresh, "refresh")
            sequence.attach_mock(pause, "pause")
            job.run(context=context, prefixes=["Wikipedia:Custom"])
        assert sequence.mock_calls == [
            call.refresh(context.site, "A"),
            call.pause(15),
            call.refresh(context.site, "B"),
        ]
        failed = service.action_store().read(
            cache_key("pexbot", "zhwiki", "A"),
        )
        completed = service.action_store().read(
            cache_key("pexbot", "zhwiki", "B"),
        )
        assert failed is not None
        assert completed is not None
        assert failed.manifest["publication"]["state"] == "unconfirmed"
        assert completed.manifest["publication"]["state"] == "delegated"

    def test_already_updated_reports_are_skipped_in_both_modes(self) -> None:
        """Record a recent edit and skip proposals and refreshes."""
        checked_at = dt.datetime(2026, 10, 18, 0, 5, tzinfo=dt.UTC)
        for dry in (False, True):
            context = JobContext(_site(), dt.date(2000, 1, 1), dry=dry)
            with (
                self.subTest(dry=dry),
                patch.object(
                    job,
                    "job_run",
                    return_value=nullcontext(context),
                ),
                patch.object(job, "subscribed_titles", return_value=["A"]),
                patch.object(job, "_utc_now", return_value=checked_at),
                patch.object(
                    service,
                    "edited_by_between",
                    return_value=True,
                ) as history,
                patch.object(job, "_refresh") as refresh,
                patch.object(job.urllib.request, "urlopen") as request,
                patch.object(job.time, "sleep") as pause,
                self.assertLogs(job._LOGGER, level="INFO") as logs,
            ):
                job.run(context=context)
            history.assert_called_once_with(
                context.site,
                "A",
                user="PexBot",
                since=checked_at - dt.timedelta(hours=24),
                until=checked_at,
            )
            refresh.assert_not_called()
            request.assert_not_called()
            pause.assert_not_called()
            assert context.notes == [
                (
                    "Skipped PexBot refresh: A. PexBot already edited "
                    "this page within the last 24 hours."
                ),
            ]
            assert context.notes[0] in logs.output[-1]

    @staticmethod
    def test_each_live_attempt_adds_one_cooldown_before_next_report() -> None:
        """Consume each pause once even before consecutive skips."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        sequence = Mock()
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(
                job,
                "subscribed_titles",
                return_value=[
                    "Skip first",
                    "A",
                    "Skip middle",
                    "Skip middle again",
                    "B",
                    "Skip last",
                ],
            ),
            patch.object(
                service,
                "edited_by_between",
                side_effect=[True, False, True, True, False, True],
            ),
            patch.object(job, "_refresh") as refresh,
            patch.object(job.time, "sleep") as pause,
        ):
            sequence.attach_mock(refresh, "refresh")
            sequence.attach_mock(pause, "pause")
            job.run(context=context)
        assert sequence.mock_calls == [
            call.refresh(context.site, "A"),
            call.pause(15),
            call.refresh(context.site, "B"),
            call.pause(15),
        ]

    def test_history_failure_suppresses_refresh_and_continues(self) -> None:
        """Suppress refreshes with unreadable history and continue."""
        context = JobContext(_site(), dt.date(2026, 10, 3), dry=False)
        error = RuntimeError("history unavailable")
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(job, "subscribed_titles", return_value=["A", "B"]),
            patch.object(
                service,
                "edited_by_between",
                side_effect=[error, False],
            ),
            patch.object(job, "_refresh") as refresh,
            patch.object(job.time, "sleep") as pause,
            self.assertLogs(job._LOGGER, level="ERROR"),
            self.assertRaises(ExceptionGroup) as raised,
        ):
            job.run(context=context)
        assert raised.exception.exceptions == (error,)
        refresh.assert_called_once_with(context.site, "B")
        pause.assert_not_called()

    @staticmethod
    def test_each_report_uses_current_utc_instant_across_midnight() -> None:
        """Advance the rolling window despite an old report anchor."""
        context = JobContext(_site(), dt.date(2000, 1, 1), dry=True)
        before_midnight = dt.datetime(2026, 10, 18, 23, 59, tzinfo=dt.UTC)
        after_midnight = dt.datetime(2026, 10, 19, 0, 1, tzinfo=dt.UTC)
        with (
            patch.object(job, "job_run", return_value=nullcontext(context)),
            patch.object(job, "subscribed_titles", return_value=["A", "B"]),
            patch.object(
                job,
                "_utc_now",
                side_effect=[before_midnight, after_midnight],
            ),
            patch.object(
                service,
                "edited_by_between",
                return_value=False,
            ) as history,
            patch.object(job.urllib.request, "urlopen") as request,
            patch.object(job.time, "sleep") as pause,
        ):
            job.run(context=context)
        assert history.call_args_list == [
            call(
                context.site,
                "A",
                user="PexBot",
                since=before_midnight - dt.timedelta(hours=24),
                until=before_midnight,
            ),
            call(
                context.site,
                "B",
                user="PexBot",
                since=after_midnight - dt.timedelta(hours=24),
                until=after_midnight,
            ),
        ]
        request.assert_not_called()
        pause.assert_not_called()
