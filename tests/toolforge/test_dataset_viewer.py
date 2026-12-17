"""Verify safe project-file selection and readable previews."""

# Keep fixed protocol/preview assertions and repository exception style.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import html
import io
import os
import re
import tempfile
from http import HTTPStatus
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import polars as pl
from starlette.testclient import TestClient
from status_fixtures import status_snapshot
from test_consistency_presentation import consistency_snapshot

from data import parquet_preview, project_data
from data.caching import consistency as consistency_cache
from data.paths import storage_key
from data.runtime import dataset_updates
from shared.review_sources import DISCUSSION_VARIANTS
from shared.support.cache import ParquetCache
from shared.support.files import atomic_json
from shared.support.parquet_tables import read_table
from webservice.datasets import (
    DatasetSelectionError,
    dataset_available,
    read_dataset,
)
from webservice.pages import render_dataset
from webservice.presentation import Interface
from webservice.server import create_app

_BOUNDARY = dt.date(2026, 11, 3)
_NOW = dt.datetime(2026, 11, 3, 0, 1, tzinfo=dt.UTC)
_PROJECT = "Example & Project"
_ROWS = 53


class _DescriptorReader(io.BufferedReader):
    """Reject Python payload copies from a usable descriptor."""

    def read(self, size: int = -1) -> bytes:
        """Fail if Polars tries to copy a Python file-like payload.

        Raises:
            AssertionError: A preview attempted a Python payload read.
        """
        message = f"Unexpected Python read({size}) on fd {self.fileno()}."
        raise AssertionError(message)


def _members() -> pl.DataFrame:
    """Provide valid public rows with zero and null observations.

    Returns:
        Canonical project members requiring no source client.
    """
    return pl.DataFrame(
        {
            "page_id": list(range(1, _ROWS + 1)),
            "page_namespace": [0] * _ROWS,
            "page_title": [f"Member {number:02}" for number in range(_ROWS)],
            "rev_id": list(range(100, 100 + _ROWS)),
            "talk_page_rev": [None] * _ROWS,
            "pa_class": ["C"] * _ROWS,
            "pa_importance": ["Low"] * _ROWS,
            "talk_page_id": [None] * _ROWS,
            "page_is_redirect": [0] * _ROWS,
            "page_length": [0] * _ROWS,
            "taskforces": [[]] * _ROWS,
            "page_rev_timestamp": [None] * _ROWS,
            "pa_taskforces": [[]] * _ROWS,
        },
        schema=project_data.SCHEMA,
    )


def dataset_fixture() -> dict:
    """Describe a synthetic capture for responsive browser checks.

    Returns:
        Public metadata and three rows without reading runtime files.
    """
    frame = (
        _members()
        .head(3)
        .with_columns(
            pl
            .when(pl.col("page_id") == 1)
            .then(pl.lit("Long unbroken title " + "LongTitle" * 30))
            .otherwise(pl.col("page_title"))
            .alias("page_title"),
        )
    )
    schema = {name: str(dtype) for name, dtype in frame.schema.items()}
    return {
        "file": "data/parsed/projects/enwiki/Example & Project/"
        "2026/20261102.parquet",
        "name": "20261102.parquet",
        "wiki": "enwiki",
        "project": _PROJECT,
        "manifest": {
            "metadata": {
                "snapshot_date": "2026-11-02",
                "boundary_date": "2026-11-03",
            },
            "started_at": _NOW.isoformat(),
            "finished_at": (_NOW + dt.timedelta(seconds=3)).isoformat(),
            "schema": 1,
            "generation": "20261103T000100000000Z",
            "application_version": "1.0.0a9",
            "sha256": "a" * 64,
        },
        "storage": {"written_at": "2026-11-03T00:01:04+00:00"},
        "columns": frame.columns,
        "schema": list(schema.items()),
        "rows": frame.to_dicts(),
        "row_count": _ROWS,
        "preview_limit": 50,
        "page": 1,
        "page_count": 2,
    }


class TestDatasetViewer(TestCase):
    """Expose only validated snapshots with bounded escaped previews."""

    def setUp(self) -> None:
        """Capture an isolated immutable file before HTTP reads."""
        self.runtime = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundle = project_data.ensure_snapshot(
            "enwiki",
            _PROJECT,
            _BOUNDARY,
            load_members=lambda _: _members(),
            runtime=self.runtime,
            observed_at=_NOW,
        )
        self.filename = self.bundle.path.relative_to(self.runtime).as_posix()
        self.app = create_app(self.runtime)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def test_daily_preview_with_selected_size(self) -> None:
        """Read a bounded second page from the daily snapshot."""
        selector = self.filename
        value = read_dataset(selector, self.runtime, 2, 20)
        assert value["file"] == self.filename
        assert "requested_file" not in value
        assert len(value["rows"]) == 20
        assert value["rows"][0]["page_title"] == "Member 20"
        response = self.client.get(
            "/data/",
            params={"file": selector, "size": "20", "page": "2", "lang": "en"},
        )
        assert response.status_code == 200
        assert 'name="size"' in response.text
        assert "size=20" in response.text
        assert "Member 39" in response.text
        assert "Member 40" not in response.text
        assert '<th scope="col" class="row-number">#</th>' in response.text
        assert re.findall(
            r'<th scope="row" class="row-number">(\d+)</th>', response.text
        ) == list(map(str, range(21, 41)))

    @staticmethod
    def test_preview_formats_typed_dates_and_preserves_clock() -> None:
        """Keep source precision and leave text values untouched."""
        day = dt.date(2025, 12, 2)
        zone = dt.timezone(dt.timedelta(hours=8))
        stamp = dt.datetime(2025, 12, 2, 12, 30, 8, 32_100, zone)
        row = {"day": day, "stamp": stamp, "text": day.isoformat()}
        data = {
            **dataset_fixture(),
            "columns": list(row),
            "schema": [
                ("day", "Date"),
                ("stamp", "Datetime"),
                ("text", "String"),
            ],
            "rows": [row],
        }
        for locale, label in (
            ("en", "2 Dec 2025"),
            ("zh-hans", "2025-12-02"),
            ("zh-hant", "2025-12-02"),
        ):
            page = render_dataset(data, locale)
            assert f'<time datetime="{day}">{label}</time>' in page
            assert (
                f'<time datetime="{stamp.isoformat()}">'
                f"{label} 12:30:08.032100+08:00</time>"
            ) in page
            assert f"<td>{day}</td>" in page

    def test_data_help_and_preview_preserve_locale_and_original_facts(
        self,
    ) -> None:
        """Show original metadata and ten rows without acquisition."""
        original = self.bundle.path.read_bytes()
        for locale in ("en", "zh-hans", "zh-hant"):
            with (
                patch("pywikibot.Site", side_effect=AssertionError("source")),
                patch(
                    "data.project_data.ensure_snapshot",
                    side_effect=AssertionError("write"),
                ),
            ):
                response = self.client.get(
                    "/data/",
                    params={"file": self.filename, "lang": locale},
                )
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert "Example &amp; Project" in response.text
            assert "20261102.parquet" in response.text
            assert "2026-11-03 00:01:00" in response.text
            assert "Member 00" in response.text
            assert "Member 09" in response.text
            assert "Member 10" not in response.text
            note = response.text.split(
                'class="ui-table-pager__range">',
                1,
            )[1].split("</span>", 1)[0]
            assert note == Interface(locale).text(
                "reports.page_status",
                start=1,
                end=10,
                total=_ROWS,
            )
            assert "page_id" in response.text
            assert "Enum(" in response.text
            assert "file=data%2Fraw%2Fproject-" in response.text
            assert 'href="/data/?' in response.text
        head = self.client.head("/data/", params={"file": self.filename})
        assert head.status_code == 200
        assert not head.content
        assert int(head.headers["Content-Length"]) > 0
        assert self.bundle.path.read_bytes() == original
        help_page = self.client.get("/data/?lang=en")
        assert help_page.status_code == 200
        assert "Select a Parquet file in the report activity log." in (
            help_page.text
        )

    def test_run_details_remove_unavailable_dataset_links(self) -> None:
        """Retain the filename after the dataset is removed."""
        status = status_snapshot()
        now = dt.datetime.now(dt.UTC)
        status["toolforge_schedules"] = {
            "active_since": (now - dt.timedelta(hours=1)).isoformat(),
            "routines": {},
            "collections": {},
        }
        run = next(iter(status["executions"].values()))
        run.update(
            started_at=(now - dt.timedelta(minutes=1)).isoformat(),
            finished_at=now.isoformat(),
        )
        run["stages"] = [
            {
                "time": run["finished_at"],
                "kind": "source_loaded",
                "title": "",
                "source": {
                    "provider": "saved",
                    "dataset": "parquet",
                    "metadata": {"file": self.filename},
                },
            },
        ]
        with (
            patch(
                "webservice.server._PublicViews._status",
                return_value=status,
            ),
            TestClient(create_app(self.runtime)) as client,
        ):
            details = "/monitor/?lang=en&run_id=" + run["run_id"]
            before = client.get(details)
            assert before.status_code == HTTPStatus.OK
            assert "data-dataset-link" in before.text
            overview = client.get("/api/live?lang=en").json()
            assert "data-dataset-link" not in overview["html"]
            assert overview["updates"] == {}
            self.bundle.path.unlink()
            after = client.get(details).text
            assert "data-dataset-link" not in after
            assert html.escape(self.filename) in after

    def test_legacy_file_write_time_remains_unknown(self) -> None:
        """Keep absent file-write metadata explicitly unknown."""
        with self.bundle.path.open("rb") as stream:
            frame, metadata = read_table(self.bundle.path, stream)
        frame.write_parquet(
            self.bundle.path,
            metadata={"aranami": metadata["aranami"]},
        )
        value = read_dataset(self.filename, self.runtime)
        assert value["storage"] is None
        response = self.client.get(
            "/data/",
            params={"file": self.filename, "lang": "en"},
        )
        assert response.status_code == 200
        assert "Not recorded" in response.text

    def test_invalid_selectors_do_not_open_other_runtime_files(self) -> None:
        """Reject traversal and noncanonical file identities."""
        for filename in (
            "../.my.cnf",
            "/data/parsed/projects/enwiki/Example/2026/20261102.parquet",
            "reports/private/history.parquet",
            "data/project-base/zhwiki/members.parquet",
            "data/project-base/enwiki/history.parquet",
            "data/parsed/projects/enwiki/../2026/20261102.parquet",
            "data/parsed/projects/enwiki/Example/2026/20261302.parquet",
            "data/parsed/projects/enwiki/Example/2026/2026-11-02.parquet",
            "data/parsed/projects/enwiki/Example/9999/99991231.parquet",
            self.filename.replace("data/raw/", "data/../raw/"),
            self.filename.replace("data/raw/", "data/raw/\x00"),
            self.filename.replace(".parquet", ".json"),
            self.filename.replace("/raw/", "//raw/"),
        ):
            with self.subTest(filename=filename):
                with self.assertRaises(DatasetSelectionError):
                    read_dataset(filename, self.runtime)
                response = self.client.get("/data/", params={"file": filename})
                assert response.status_code == 400
        for query in (
            "file=",
            "file=a&file=b",
            "file=a&download=1",
            "file=%ff",
            "q=a",
        ):
            assert self.client.get("/data/?" + query).status_code == 400

    def test_missing_corrupt_and_symlink_files_remain_distinct(self) -> None:
        """Keep unavailable states distinct without path leaks."""
        missing = self.filename.replace("20261102", "20261103")
        assert (
            self.client.get("/data/", params={"file": missing}).status_code
            == 404
        )
        original = self.bundle.path.read_bytes()
        self.bundle.path.write_bytes(b"invalid parquet")
        broken = self.client.get("/data/", params={"file": self.filename})
        assert broken.status_code == 503
        assert str(self.runtime) not in broken.text
        target = self.runtime / "private.parquet"
        target.write_bytes(original)
        self.bundle.path.unlink()
        self.bundle.path.symlink_to(target)
        unsafe = self.client.get("/data/", params={"file": self.filename})
        assert unsafe.status_code == 503
        assert "private.parquet" not in unsafe.text

    def test_owner_metadata_matches_preview(self) -> None:
        """Retain exact storage schema, nulls and source generation."""
        value = read_dataset(self.filename, self.runtime)
        assert value["row_count"] == _ROWS
        assert len(value["rows"]) == 10
        assert [row["page_id"] for row in value["rows"]] == list(range(1, 11))
        assert value["rows"][0]["page_length"] == 0
        assert value["rows"][0]["talk_page_latest"] is None
        assert value["storage"]["rows"] == _ROWS
        assert value["storage"]["columns"] == dict(value["schema"])
        assert (
            value["manifest"]["generation"]
            == self.bundle.manifest["generation"]
        )
        assert value["storage"]["contract"] == "daily-project-data"
        assert (
            dt.datetime.fromisoformat(
                value["storage"]["written_at"],
            ).utcoffset()
            == dt.timedelta()
        )

    def test_ascii_project_files_keep_original_names_and_old_links(
        self,
    ) -> None:
        """Resolve both selectors to the same saved project facts."""
        project = "电子游戏 & Example"
        saved = project_data.ensure_snapshot(
            "enwiki",
            project,
            _BOUNDARY,
            load_members=lambda _: _members(),
            runtime=self.runtime,
            observed_at=_NOW,
        )
        current = saved.path.relative_to(self.runtime).as_posix()
        legacy = (
            "data/parsed/projects/enwiki/电子游戏 & Example/"
            "2026/20261102.parquet"
        )
        assert (
            current
            == project_data
            .snapshot_path(
                "enwiki",
                project,
                _BOUNDARY,
                runtime=self.runtime,
            )
            .relative_to(self.runtime)
            .as_posix()
        )
        assert current.isascii()
        original = saved.path.read_bytes()
        for filename in (current, legacy):
            with self.subTest(filename=filename):
                value = read_dataset(filename, self.runtime, 2, 50)
                assert value["wiki"] == "enwiki"
                assert value["project"] == project
                assert value["manifest"] == saved.manifest
                assert [row["page_id"] for row in value["rows"]] == [
                    51,
                    52,
                    53,
                ]
                response = self.client.get(
                    "/data/",
                    params={"file": filename, "lang": "en"},
                )
                assert response.status_code == 200
                assert "电子游戏 &amp; Example" in response.text
        assert saved.path.read_bytes() == original
        assert not (self.runtime / legacy).exists()

    def test_unmigrated_project_preview_retains_legacy_bytes(self) -> None:
        """Read old Unicode data without making its new path."""
        project = "电子游戏"
        saved = project_data.ensure_snapshot(
            "enwiki",
            project,
            _BOUNDARY,
            load_members=lambda _: _members(),
            runtime=self.runtime,
            observed_at=_NOW,
        )
        filename = "data/parsed/projects/enwiki/电子游戏/2026/20261102.parquet"
        legacy = self.runtime / filename
        legacy.parent.mkdir(parents=True)
        saved.path.rename(legacy)
        original = legacy.read_bytes()
        value = read_dataset(filename, self.runtime)
        assert value["project"] == project
        assert value["manifest"] == saved.manifest
        assert legacy.read_bytes() == original
        assert not saved.path.exists()

    def test_generated_and_literal_target_names_keep_separate_previews(
        self,
    ) -> None:
        """Read two current paths with overlapping logical spellings."""
        unicode_project = "电子游戏"
        literal_project = storage_key(unicode_project)
        captures = [
            (
                project,
                project_data.ensure_snapshot(
                    "enwiki",
                    project,
                    _BOUNDARY,
                    load_members=lambda _: _members(),
                    runtime=self.runtime,
                    observed_at=_NOW,
                ),
            )
            for project in (unicode_project, literal_project)
        ]
        paths = {saved.path for _, saved in captures}
        assert len(paths) == 2
        for project, saved in captures:
            with self.subTest(project=project):
                filename = saved.path.relative_to(self.runtime).as_posix()
                assert filename.isascii()
                original = saved.path.read_bytes()
                value = read_dataset(filename, self.runtime)
                assert value["project"] == project
                assert value["manifest"] == saved.manifest
                response = self.client.get(
                    "/data/",
                    params={"file": filename, "lang": "en"},
                )
                assert response.status_code == 200
                assert project in response.text
                assert saved.path.read_bytes() == original

    def test_misplaced_ascii_capture_is_not_another_projects_evidence(
        self,
    ) -> None:
        """Reject a valid file moved under another project's digest."""
        project = "电子游戏"
        saved = project_data.ensure_snapshot(
            "enwiki",
            project,
            _BOUNDARY,
            load_members=lambda _: _members(),
            runtime=self.runtime,
            observed_at=_NOW,
        )
        other = project_data.snapshot_path(
            "enwiki",
            "電子遊戲",
            _BOUNDARY,
            runtime=self.runtime,
        )
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_bytes(saved.path.read_bytes())
        response = self.client.get(
            "/data/",
            params={"file": other.relative_to(self.runtime).as_posix()},
        )
        assert response.status_code == 503
        assert saved.path.exists()

    def test_pages_keep_saved_order(
        self,
    ) -> None:
        """Read ten-row pages without using eager file readers."""
        filename = "cache/example/20261110T152000.parquet"
        path = self.runtime / filename
        frame = pl.DataFrame({
            "number": list(range(103)),
            "value": [None, "", "<script>alert(1)</script>"] + ["x"] * 100,
        })
        ParquetCache(
            schema=frame.schema,
            contract="preview-fixture",
            max_rows=200,
            max_bytes=1024 * 1024,
        ).write(path, frame)
        original = path.read_bytes()
        open_file = os.fdopen
        collect = pl.LazyFrame.collect

        def bounded_collect(scan: pl.LazyFrame) -> pl.DataFrame:
            """Keep each collected result within one viewer page.

            Returns:
                The original lazy query result.
            """
            result = collect(scan)
            assert result.height <= parquet_preview.PAGE_SIZE
            return result

        def descriptor_reader(descriptor: int, mode: str) -> _DescriptorReader:
            """Keep descriptor access while rejecting eager reads.

            Returns:
                Reader instrumenting the descriptor passed to Polars.
            """
            return _DescriptorReader(open_file(descriptor, mode, buffering=0))

        with (
            patch.object(
                pl,
                "read_parquet",
                side_effect=AssertionError("eager"),
            ),
            patch.object(
                parquet_preview.os,
                "fdopen",
                side_effect=descriptor_reader,
            ),
            patch.object(pl.LazyFrame, "collect", bounded_collect),
        ):
            first = read_dataset(filename, self.runtime)
            second = read_dataset(filename, self.runtime, 2)
            last = read_dataset(filename, self.runtime, 99)
            project = read_dataset(self.filename, self.runtime, 6)
        assert [row["number"] for row in first["rows"]] == list(range(10))
        assert [row["number"] for row in second["rows"]] == list(
            range(10, 20),
        )
        assert [row["number"] for row in last["rows"]] == [100, 101, 102]
        assert last["page"] == last["page_count"] == 11
        assert [row["page_id"] for row in project["rows"]] == [51, 52, 53]
        assert first["rows"][0]["value"] is None
        assert first["rows"][1]["value"] == ""  # ruff: ignore[compare-to-empty-string]
        response = self.client.get(
            "/data/",
            params={"file": filename, "lang": "en"},
        )
        assert response.status_code == 200
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text
        assert "preview-fixture" in response.text
        assert "page=2" in response.text
        assert "Page 1 of 11" in response.text
        assert "Last page" in response.text
        assert "Columns" in response.text
        assert path.read_bytes() == original
        path.unlink()
        assert (
            self.client.get("/data/", params={"file": filename}).status_code
            == 404
        )

    def test_large_page_navigation_stays_bounded_and_preserves_selectors(
        self,
    ) -> None:
        """Keep large-file navigation bounded."""
        for current, expected in (
            (1, {2, 20_000}),
            (10_000, {1, 9999, 10_001, 20_000}),
            (20_000, {1, 19_999}),
        ):
            for locale in ("en", "zh-hans", "zh-hant"):
                with self.subTest(page=current, locale=locale):
                    output = render_dataset(
                        {
                            **dataset_fixture(),
                            "page": current,
                            "page_count": 20_000,
                            "row_count": 1_000_000,
                        },
                        locale,
                    )
                    links = [
                        parse_qs(urlsplit(html.unescape(link)).query)
                        for link in re.findall(
                            r'data-dataset-page href="([^"]+)"',
                            output,
                        )
                    ]
                    assert len(links) <= 4
                    assert {int(link["page"][0]) for link in links} == expected
                    assert all(link["lang"] == [locale] for link in links)
                    assert all(
                        link["file"] == [dataset_fixture()["file"]]
                        for link in links
                    )
                    assert (
                        f'name="page" min="1" max="20000" value="{current}"'
                        in output
                    )
                    assert "dataset-page-numbers" not in output
                    assert output.count("data-no-pagination") == 2

    def test_legacy_report_preview_keeps_write_metadata_unknown(self) -> None:
        """Inspect legacy rows without inventing write facts."""
        filename = "data/parsed/legacy/example.parquet"
        path = self.runtime / filename
        path.parent.mkdir(parents=True)
        pl.DataFrame({"value": [0, None]}).write_parquet(path)
        value = read_dataset(filename, self.runtime)
        assert value["storage"] is None
        assert value["rows"] == [{"value": 0}, {"value": None}]
        response = self.client.get(
            "/data/",
            params={"file": filename, "lang": "en"},
        )
        assert response.status_code == 200
        assert "Not recorded" in response.text

    def test_retained_report_restores_saved_assessment_types(self) -> None:
        """Keep saved assessment types in generic report previews."""
        filename = "data/parsed/reports/example/generation/members.parquet"
        path = self.runtime / filename
        frame = pl.DataFrame({"pa_class": ["C", "FA"]}).cast({
            "pa_class": pl.Enum(["C", "FA"]),
        })
        ParquetCache(
            schema=frame.schema,
            contract="report-preview-fixture",
            max_rows=100,
            max_bytes=1024 * 1024,
        ).write(path, frame)
        value = read_dataset(filename, self.runtime)
        assert "Enum(" in dict(value["schema"])["pa_class"]
        assert value["rows"] == [{"pa_class": "C"}, {"pa_class": "FA"}]

    def test_cache_rejects_links_and_bad_metadata(
        self,
    ) -> None:
        """Reject linked ancestors and mismatched metadata."""
        filename = "cache/example/20261110T152000.parquet"
        path = self.runtime / filename
        path.parent.mkdir(parents=True)
        frame = pl.DataFrame({"value": [1, 2]})
        cache = ParquetCache(
            schema=frame.schema,
            contract="preview-fixture",
            max_rows=200,
            max_bytes=1024 * 1024,
        )
        cache.write(path, frame)
        private = self.runtime / "private"
        path.parent.rename(private)
        path.parent.symlink_to(private, target_is_directory=True)
        assert (
            self.client.get("/data/", params={"file": filename}).status_code
            == 503
        )
        path.parent.unlink()
        private.rename(path.parent)
        metadata = pl.read_parquet_metadata(path)
        frame.head(1).write_parquet(path, metadata=metadata)
        assert (
            self.client.get("/data/", params={"file": filename}).status_code
            == 503
        )
        for query in (
            "page=0",
            "page=-1",
            "page=1.5",
            "page=1&page=2",
            "page=%ff",
        ):
            response = self.client.get("/data/?file=" + filename + "&" + query)
            assert response.status_code == 400
        for unsafe in (
            "cache/../private.parquet",
            "cache/.hidden.parquet",
            "cache//example.parquet",
            "state/private.parquet",
            "dry-run/cache/example.parquet",
        ):
            with self.assertRaises(DatasetSelectionError):
                read_dataset(unsafe, self.runtime)


class TestPrivateDatasets(TestCase):
    """Protect inputs and allow selected datasets."""

    def setUp(self) -> None:
        """Open a local viewer without acquiring project evidence."""
        self.runtime = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client = TestClient(create_app(self.runtime))
        self.addCleanup(self.client.close)

    def test_private_and_staged_files_have_no_public_selectors(self) -> None:
        """Reject private paths before reading the footer."""
        for filename in (
            "cache/revision-contents/revision-text/key/20261103T000100.parquet",
            "cache/current-article-revisions/zhwiki/1.parquet",
            "cache/newsletter-revisions.parquet",
            "cache/today-in-history/20261103T000100.parquet",
            "data/parsed/consistency/20261103T000100.parquet",
            "data/parsed/project-alerts.parquet",
            "data/parsed/article-extracts/20261103T000100.parquet",
            "data/parsed/review-comment-links/20261103T000100.parquet",
            "data/parsed/discussion-sources-30d-v4/20261103T000100.parquet",
            "data/parsed/newsletter-revisions/20261103T000100.parquet",
            "data/parsed/newsletter-revisions--20261103T000100.parquet",
            "data/revisions/history/zhwiki/01/1.parquet",
            "cache/report-staging/generation-abc/pages.parquet",
            f"data/parsed/article-query/stage-abc/{'1' * 32}/zh-plan.parquet",
            f"cache/dataset-updates/{'a' * 32}/{'b' * 64}.parquet",
        ):
            with self.subTest(filename=filename):
                path = self.runtime / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                pl.DataFrame({"value": ["private"]}).write_parquet(path)
                assert dataset_updates.public_path(path, self.runtime) is None
                assert not dataset_available(filename, self.runtime)
                response = self.client.get("/data/", params={"file": filename})
                assert response.status_code == HTTPStatus.BAD_REQUEST
                assert filename not in response.text

    def test_repair_headers_stay_with_the_visibility_checked_reader(
        self,
    ) -> None:
        """Block repair projections even after a path is reused."""
        data = {**consistency_snapshot()["consistency"], "checks": []}
        assert data["repair_inputs"]
        assert data["section0_repairs"]
        filename = "data/parsed/other.parquet"
        path = self.runtime / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        pl.DataFrame({"page_id": [1]}).write_parquet(path)
        with patch.object(
            pl, "read_parquet_metadata", wraps=pl.read_parquet_metadata
        ) as footer:
            for _ in range(200):
                assert dataset_available(filename, self.runtime)
            with path.open("rb"):
                assert dataset_available(filename, self.runtime)
            footer.assert_called_once()
        for name in ("consistency", "consistency-repairs", "other"):
            with self.subTest(name=name):
                source = path.with_name(f"{name}.parquet")
                consistency_cache.save(source, {"data": data})
                assert consistency_cache.read(source)["data"] == data
                selector = source.relative_to(self.runtime).as_posix()
                assert not dataset_available(selector, self.runtime)
                assert (
                    dataset_updates.baseline_evidence(
                        source, self.runtime, "a" * 32, preserve=True
                    )
                    is None
                )
                response = self.client.get("/data/", params={"file": selector})
                assert response.status_code == (
                    HTTPStatus.SERVICE_UNAVAILABLE
                    if name == "other"
                    else HTTPStatus.BAD_REQUEST
                )
                assert "original_text" not in response.text
                assert "section0_repairs" not in response.text

    def test_copied_revision_tables_never_expose_rows(self) -> None:
        """Keep private contracts and legacy columns out of links."""
        filename = "cache/example/copied.parquet"
        path = self.runtime / filename
        path.parent.mkdir(parents=True)
        for contract, columns in (
            ("newsletter-revision-text:1", {"text": ["private-body"]}),
            ("public-article-history:1", {"user": ["private-actor"]}),
            ("today-in-history:1", {"text": ["private-body"]}),
            ("report-table:inputs", {"payload": ["private-body"]}),
            ("project-alert-metadata:2", {"user": ["private-actor"]}),
            (None, {key: ["private-body"] for key in DISCUSSION_VARIANTS}),
            (None, {"revision_id": [1], "text": ["private-body"]}),
            (None, {"revision": [1], "sha1": ["x"], "text": ["private-body"]}),
        ):
            with self.subTest(contract=contract):
                table = pl.DataFrame(columns)
                if contract:
                    ParquetCache(
                        schema=table.schema,
                        contract=contract,
                        max_rows=1,
                        max_bytes=1024 * 1024,
                    ).write(path, table)
                else:
                    table.write_parquet(path)
                assert not dataset_available(filename, self.runtime)
                assert (
                    dataset_updates.file_evidence(path, self.runtime) is None
                )
                with patch.object(
                    pl, "scan_parquet", side_effect=AssertionError
                ):
                    response = self.client.get(
                        "/data/", params={"file": filename}
                    )
                assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
                assert "private-body" not in response.text
                assert "private-actor" not in response.text

    def test_query_preview_requires_a_selected_generation(self) -> None:
        """Wait for the selector to commit a renamed generation."""
        generation = "a" * 32
        root = self.runtime / "data/parsed/article-query"
        path = root / generation / "zh-plan.parquet"
        path.parent.mkdir(parents=True)
        filename = path.relative_to(self.runtime).as_posix()
        pl.DataFrame({"page_id": [1]}).write_parquet(path)
        assert not dataset_available(filename, self.runtime)
        assert dataset_updates.public_path(path, self.runtime) is None
        with self.assertRaises(LookupError):
            read_dataset(filename, self.runtime)
        atomic_json(
            root / "current.json",
            {
                "generation": generation,
                "schema": 2,
                "previous": None,
                "observed_at": {
                    "zh": _NOW.isoformat(),
                    "en": _NOW.isoformat(),
                },
            },
            max_bytes=4096,
        )
        assert dataset_available(filename, self.runtime)
        assert dataset_updates.public_path(path, self.runtime) == filename
        assert read_dataset(filename, self.runtime)["rows"] == [{"page_id": 1}]
