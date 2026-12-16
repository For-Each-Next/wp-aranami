"""Keep all prepared corrections beyond the compact dashboard."""

# Protocol bounds and private HTTP helpers are regression assertions.
# ruff: file-ignore[magic-value-comparison,private-member-access]

from __future__ import annotations

import copy
import json
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from starlette.testclient import TestClient
from test_consistency_presentation import consistency_snapshot

from data import revision_invalidations
from data.caching import consistency as consistency_cache, repair_metadata
from data.consistency import repair_identity, review_repair, valid_result
from data.project_revision_database import CONFIG_PATH
from data.revisions import TALK_INVENTORY_SCHEMA, RevisionStore
from data.website import (
    APPEARANCE_SECTIONS,
    MAX_SNAPSHOT_BYTES,
    REPORT_KEYS,
    read_snapshot,
    validate_dashboard_snapshot,
)
from runtime.fetch import consistency_repairs as coordinator
from webservice import consistency, server


def _snapshot(count: int = 1) -> dict:
    """Build valid checked heads and one finding for each correction.

    Returns:
        Acquired facts that need section-zero projection before serving.
    """
    result = consistency_snapshot()["consistency"]
    source = next(iter(result["repair_inputs"].values()))
    finding = next(row for row in result["items"] if row.get("repair_id"))
    inputs = {}
    items = []
    for index in range(1, count + 1):
        record = {
            **copy.deepcopy(source),
            "page_id": index,
            "talk_page_id": index + 1000,
            "revision_id": index + 200,
            "title": f"Talk:Game {index:04}",
            "original_text": source["original_text"]
            + "<!-- preserved source "
            + "x" * 3000
            + " -->\n",
        }
        record["id"] = repair_identity(record)
        inputs[record["id"]] = record
        items.append({
            **finding,
            "id": f"homepage_history:{index}",
            "page_id": index,
            "title": f"Game {index:04}",
            "checked_title": record["title"],
            "checked_revision": record["revision_id"],
            "repair_id": record["id"],
        })
    result.update(
        items=items,
        repair_inputs=inputs,
        section0_repairs={},
        checks=[
            {
                "check_id": "gan",
                "status": "complete",
                "checked_count": count,
                "issue_count": count,
            },
        ],
    )
    assert valid_result(result)
    return {"consistency": result}


def _dashboard(data: dict) -> dict:
    """Place checked consistency data in a validated public envelope.

    Returns:
        Complete dashboard metadata with other reports unavailable.
    """
    stamp = data["checked_at"]
    snapshot = {
        "schema": 2,
        "period": {
            "label": "fixture",
            "start": "2026-11-02",
            "end": "2026-11-03",
        },
        "updated_at": stamp,
        "reports": {
            name: {
                "config_id": "a" * 64,
                "refresh_interval_seconds": 3600,
                "failed": False,
                "last_success_at": stamp,
                "last_attempt_at": stamp,
            }
            for name in REPORT_KEYS
        },
        "homepage": {
            key: None
            for values in APPEARANCE_SECTIONS.values()
            for key in values
        },
        **dict.fromkeys(REPORT_KEYS),
        "consistency": data,
        "sources": [],
        "errors": [],
    }
    assert validate_dashboard_snapshot(snapshot)
    return snapshot


class TestConsistencyRepairSidecar(TestCase):
    """Serve complete prepared repairs with safe compact fallbacks."""

    @staticmethod
    def test_retire_cached_recent_death_repairs_only() -> None:
        """Filter old direct and mixed repairs from both saved views."""
        data = _snapshot(3)["consistency"]
        first, mixed, other = data["items"]
        source = "Template:Itn/Recentdeaths"
        first.update(source_title=source, expected_field="itndate")
        mixed["appearance_history"] = [
            {
                "source_title": source,
                "source_url": first["source_url"],
                "field": "itndate",
                "date": first["event_date"],
                "observed_at": first["observed_at"],
            }
        ]
        data["sources"] = [{"label": source, "url": first["source_url"]}]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, _dashboard(data))
            assert len(read_snapshot(path)["consistency"]["items"]) == 3
            with TestClient(server.create_app(root)) as client:
                public = client.get("/api/dashboard").json()["consistency"]
                assert valid_result(public)
                assert [item["title"] for item in public["items"]] == [
                    other["title"]
                ]
                assert public["sources"] == []
                assert public["checks"][0]["status"] == "unavailable"
                assert public["checks"][0]["issue_count"] == 1
                assert set(public["section0_repairs"]) == {other["repair_id"]}
                assert set(public["repair_inputs"]) == {other["repair_id"]}
                html = client.get("/checks/?lang=en").text
                assert source not in html
                assert other["repair_id"] in html
                for item in (first, mixed):
                    assert item["repair_id"] not in html
                    response = client.get(
                        "/api/consistency-repair",
                        params={"aranami-action-id": item["repair_id"]},
                    )
                    assert response.status_code == HTTPStatus.NOT_FOUND

    @staticmethod
    def test_history_fragments_slice_and_reuse_current_projection() -> None:
        """Project visible reports and reuse their saved inputs."""
        data = _snapshot(25)["consistency"]
        data["items"].append({
            **data["items"][0],
            "kind": "nomination_banner",
            "title": "Separate nomination",
            "id": "nomination_banner:1",
            "repair_id": None,
        })
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, _dashboard(data))
            with (
                patch.object(
                    consistency_cache,
                    "read",
                    wraps=consistency_cache.read,
                ) as read_sidecar,
                patch.object(
                    server,
                    "observed_repair_heads",
                    wraps=server.observed_repair_heads,
                ) as read_heads,
                patch.object(
                    consistency,
                    "review_repair",
                    wraps=consistency.review_repair,
                ) as resolve,
            ):
                client = TestClient(server.create_app(runtime))
                first = client.get("/checks/?lang=en")
                assert first.status_code == HTTPStatus.OK
                assert "Separate nomination" in first.text
                assert "Game 0011" not in first.text
                assert resolve.call_count == 10
                headers = {"Accept": consistency.CHECKS_HISTORY_MEDIA_TYPE}
                target = "/checks/?page=2&issue=good&lang=zh-hant"
                second = client.get(target, headers=headers)
                assert second.status_code == HTTPStatus.OK
                assert second.headers["Content-Type"] == headers["Accept"]
                assert second.headers["Content-Language"] == "zh-Hant"
                findings = second.text.count('<div class="consistency-card"')
                assert findings == 10
                assert "Game 0011" in second.text
                assert "Game 0021" not in second.text
                assert "Separate nomination" not in second.text
                assert "<!DOCTYPE" not in second.text
                assert (
                    "issue=good&amp;lang=en#consistency_history" in second.text
                )
                assert resolve.call_count == 20
                assert read_sidecar.call_count == read_heads.call_count == 1
                cached = client.get(
                    target,
                    headers={
                        **headers,
                        "If-None-Match": second.headers["ETag"],
                    },
                )
                assert cached.status_code == HTTPStatus.NOT_MODIFIED
                assert cached.content == b""
                assert resolve.call_count == 20
                assert read_sidecar.call_count == read_heads.call_count == 1
                invalid = client.get(
                    "/checks/?page=1&page=2&lang=en",
                    headers=headers,
                )
                assert invalid.status_code == HTTPStatus.BAD_REQUEST
                assert read_sidecar.call_count == 1

    @staticmethod
    def test_history_validator_tracks_heads_and_sidecar_independently() -> (
        None
    ):
        """Require fresh proposals after their saved inputs change."""
        data = _snapshot(2)["consistency"]
        first, second = data["repair_inputs"].values()
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, _dashboard(data))
            sidecar = path.with_name("consistency-repairs.parquet")
            prepared = consistency_cache.read(sidecar)
            headers = {"Accept": consistency.CHECKS_HISTORY_MEDIA_TYPE}
            with patch.object(
                consistency_cache,
                "read",
                wraps=consistency_cache.read,
            ) as read_sidecar:
                client = TestClient(server.create_app(runtime))
                target = "/checks/?lang=en"
                before = client.get(target, headers=headers)
                assert before.status_code == HTTPStatus.OK
                assert f"aranami-action-id={first['id']}" in before.text
                page_id, revision = first["talk_page_id"], first["revision_id"]
                RevisionStore.for_wiki(
                    runtime,
                    "zhwiki",
                ).record_talk_inventory(
                    [page_id],
                    pl.DataFrame(
                        [(page_id, revision, False, revision, revision)],
                        schema=TALK_INVENTORY_SCHEMA,
                        orient="row",
                    ),
                )
                retired = client.get(
                    target,
                    headers={
                        **headers,
                        "If-None-Match": before.headers["ETag"],
                    },
                )
                assert retired.status_code == HTTPStatus.OK
                assert retired.headers["ETag"] != before.headers["ETag"]
                assert "Game 0001" in retired.text
                assert f"aranami-action-id={first['id']}" not in retired.text
                assert f"aranami-action-id={second['id']}" in retired.text
                assert read_sidecar.call_count == 1
                prepared["data"]["items"][0]["title"] = "Changed saved finding"
                consistency_cache.save(sidecar, prepared)
                changed = client.get(
                    target,
                    headers={
                        **headers,
                        "If-None-Match": retired.headers["ETag"],
                    },
                )
                assert changed.status_code == HTTPStatus.OK
                assert changed.headers["ETag"] != retired.headers["ETag"]
                assert "Changed saved finding" in changed.text
                assert f"aranami-action-id={first['id']}" not in changed.text
                assert read_sidecar.call_count == 2

    @staticmethod
    def test_newer_and_hidden_talk_revisions_retire_their_actions() -> None:
        """Reject stale repairs and retain the underlying findings."""
        snapshot = coordinator.prepare_snapshot_repairs(_snapshot(2))
        consistency = snapshot["consistency"]
        first, second = consistency["repair_inputs"].values()
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            revisions = RevisionStore.for_wiki(runtime, "zhwiki")
            owner, checked = first["talk_page_id"], first["revision_id"]
            observations = pl.DataFrame(
                [(owner, checked + 100, True, checked, checked + 100)],
                schema=TALK_INVENTORY_SCHEMA,
                orient="row",
            )
            with patch.object(
                server._PublicViews,
                "_dashboard",
                return_value=snapshot,
            ):
                client = TestClient(server.create_app(runtime))
                before = client.get("/checks/?lang=zh-hant")
                assert f"aranami-action-id={first['id']}" in before.text
                assert f"aranami-action-id={second['id']}" in before.text
                revisions.record_talk_inventory([owner], observations)
                updated = client.get("/checks/?lang=zh-hant")
                assert updated.status_code == HTTPStatus.OK
                assert f"aranami-action-id={first['id']}" not in updated.text
                assert f"aranami-action-id={second['id']}" in updated.text
                for plan, status in (
                    (first, HTTPStatus.GONE),
                    (second, HTTPStatus.OK),
                ):
                    assert (
                        client.get(
                            "/api/consistency-repair",
                            params={"aranami-action-id": plan["id"]},
                        ).status_code
                        == status
                    )
                revisions.unavailable(second["revision_id"])
                response = client.get(
                    "/api/consistency-repair",
                    params={"aranami-action-id": second["id"]},
                )
                assert response.status_code == HTTPStatus.GONE
                assert response.json() == {"error": "Gone"}
                view = client.get("/api/dashboard").json()["consistency"]
                assert view["items"] == [
                    {
                        key: value
                        for key, value in item.items()
                        if key != "repair_id"
                    }
                    for item in consistency["items"]
                ]
                assert view["checks"] == consistency["checks"]
                assert not view["section0_repairs"]
                assert not view["repair_inputs"]

    @staticmethod
    def test_exact_restriction_removes_warmed_proposal_source() -> None:
        """Retire saved excerpts after an exact revision restriction."""
        data = _snapshot(2)["consistency"]
        plan = data["repair_inputs"].pop(next(iter(data["repair_inputs"])))
        original_date = "2001-01-13"
        history = plan["history_template"]
        checked = history["text"].replace(
            "}}", f"|maindateGA={original_date}}}}}"
        )
        plan["original_text"] = plan["original_text"].replace(
            history["text"],
            checked,
        )
        history.update(text=checked, end=history["start"] + len(checked))
        plan["id"] = repair_identity(plan)
        data["repair_inputs"][plan["id"]] = plan
        data["items"][0]["repair_id"] = plan["id"]
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, _dashboard(data))
            client = TestClient(server.create_app(runtime))
            target = "/checks/?lang=en"
            media_types = (
                "text/html",
                server.browser.PAGE_DATA_TYPE,
                consistency.CHECKS_HISTORY_MEDIA_TYPE,
            )
            action = f"aranami-action-id={plan['id']}"
            for media in media_types:
                before = client.get(target, headers={"Accept": media})
                assert before.status_code == HTTPStatus.OK
                assert original_date in before.text
                assert action in before.text
            validator = before.headers["ETag"]
            revisions = RevisionStore.for_wiki(runtime, "zhwiki")
            assert not revisions.observed_talk_heads_path().exists()
            revisions.unavailable(plan["revision_id"])
            assert not revisions.observed_talk_heads_path().exists()
            for media in media_types:
                after = client.get(
                    target,
                    headers={"Accept": media, "If-None-Match": validator},
                )
                assert after.status_code == HTTPStatus.OK
                assert "Game 0001" in after.text
                assert original_date not in after.text
                assert action not in after.text
            assert after.headers["ETag"] != validator

    @staticmethod
    def test_large_findings_leave_the_summary_in_the_dashboard() -> None:
        """Retain all findings through the matching bounded sidecar."""
        snapshot = _snapshot(6)
        original = snapshot["consistency"]
        summary = {
            **original,
            "items": [],
            "sources": [],
            "repair_inputs": {},
            "section0_repairs": {},
        }
        limit = len(
            json.dumps(
                {"consistency": summary},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode(),
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(coordinator, "MAX_SNAPSHOT_BYTES", limit),
            patch.object(
                coordinator,
                "render_section0_repair",
                wraps=coordinator.render_section0_repair,
            ) as render,
        ):
            path = Path(directory) / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, snapshot)
            assert render.call_count == len(original["repair_inputs"])
            assert path.stat().st_size == limit
            assert read_snapshot(path)["consistency"] == summary
            saved = consistency_cache.read(
                path.with_name("consistency-repairs.parquet"),
            )["data"]
            assert len(saved["items"]) == len(original["items"])
            assert len(saved["section0_repairs"]) == len(original["items"])

    @staticmethod
    def test_full_result_keeps_all_actions_outside_dashboard_capacity() -> (
        None
    ):
        """Serve actions beyond older count and byte limits."""
        count = 2_550
        snapshot = _snapshot(count)
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, snapshot)
            compact = read_snapshot(path)
            prepared = consistency_cache.read(
                path.with_name("consistency-repairs.parquet"),
            )["data"]
            assert len(compact["consistency"]["section0_repairs"]) < count
            assert len(prepared["section0_repairs"]) == count
            assert len(prepared["repair_inputs"]) == count
            assert (
                len(json.dumps(prepared["repair_inputs"]).encode())
                > 4 * 1024 * 1024
            )
            assert path.stat().st_size <= MAX_SNAPSHOT_BYTES
            identity = next(reversed(prepared["section0_repairs"]))
            assert identity not in compact["consistency"]["section0_repairs"]
            before = sorted(runtime.rglob("*"))
            with patch.object(
                server._PublicViews,
                "_dashboard",
                return_value=compact,
            ):
                client = TestClient(server.create_app(runtime))
                expected = review_repair(prepared, identity)
                assert expected is not None
                response = client.get(
                    "/api/consistency-repair",
                    params={"aranami-action-id": identity},
                )
                assert response.status_code == HTTPStatus.OK
                assert response.json()["action"] == {
                    "type": "edit_section",
                    "section": 0,
                    **expected,
                }
                page = client.get("/checks/?page=255&lang=en")
                assert page.status_code == HTTPStatus.OK
                assert "aranami-action-id=" + identity in page.text
            assert sorted(runtime.rglob("*")) == before

    @staticmethod
    def test_reprojection_keeps_full_maps_and_source_guards() -> None:
        """Reformat every plan retained by source collection."""
        snapshot = _dashboard(_snapshot(768)["consistency"])
        empty = copy.deepcopy(snapshot)
        empty["consistency"].update(repair_inputs={}, section0_repairs={})
        for item in empty["consistency"]["items"]:
            item.pop("repair_id")
        baseline = len(json.dumps(empty, separators=(",", ":")).encode())
        snapshot["payload"] = "x" * (MAX_SNAPSHOT_BYTES - baseline - 300_000)
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, snapshot)
            sidecar = path.with_name("consistency-repairs.parquet")
            full = consistency_cache.read(sidecar)["data"]
            compact = read_snapshot(path)
            expected = copy.deepcopy(full["section0_repairs"])
            for proposal in full["section0_repairs"].values():
                proposal["text"] = (
                    proposal["text"].replace("\n| ", "|").replace("\n}}", "}}")
                )
            assert full["section0_repairs"] != expected
            coordinator.save_dashboard_snapshot(
                path,
                {**snapshot, "consistency": full},
            )
            retained = consistency_cache.read(sidecar)["data"]
            assert retained["section0_repairs"] == expected
            assert retained["repair_inputs"] == full["repair_inputs"]
            assert len(retained["section0_repairs"]) == 768
            updated = read_snapshot(path)
            assert len(updated["consistency"]["section0_repairs"]) < 768
            assert updated["updated_at"] == compact["updated_at"]
            assert updated["reports"] == compact["reports"]
            assert validate_dashboard_snapshot(updated)

    @staticmethod
    def test_source_and_prepared_cache_have_independent_limits() -> None:
        """Retain source envelopes above the dashboard size limit."""
        snapshot = _snapshot(768)
        snapshot["consistency"]["sources"] = [
            {
                "label": "source evidence " + "x" * 980,
                "url": f"https://zh.wikipedia.org/wiki/Source_{index}",
            }
            for index in range(5000)
        ]
        source = {"data": snapshot["consistency"]}
        assert valid_result(source["data"])
        assert len(json.dumps(source).encode()) > MAX_SNAPSHOT_BYTES
        with TemporaryDirectory() as directory:
            path = Path(directory) / "dashboard.json"
            acquired = path.with_name("consistency.parquet")
            consistency_cache.save(acquired, source)
            retained = consistency_cache.read(acquired)
            assert retained == source
            coordinator.save_dashboard_snapshot(path, snapshot)
            complete = consistency_cache.read(
                path.with_name("consistency-repairs.parquet"),
            )["data"]
            assert len(complete["section0_repairs"]) == 768
            assert set(complete["section0_repairs"]) == set(
                source["data"]["repair_inputs"],
            )
            assert len(json.dumps(complete).encode()) > MAX_SNAPSHOT_BYTES
            assert len(json.dumps(complete).encode()) < (
                consistency_cache.MAX_CACHE_BYTES
            )
            compact = json.loads(path.read_text())
            assert len(compact["consistency"]["section0_repairs"]) < 768
            assert path.stat().st_size <= MAX_SNAPSHOT_BYTES

    @staticmethod
    def test_oversized_cache_cannot_replace_the_previous_complete_result() -> (
        None
    ):
        """Keep the prior cache when an update exceeds its bound."""
        source = {"data": _snapshot()["consistency"]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "consistency.parquet"
            consistency_cache.save(path, source)
            previous = path.read_bytes()
            rejected = False
            try:
                consistency_cache.save(
                    path,
                    {
                        **source,
                        "padding": "x" * consistency_cache.MAX_CACHE_BYTES,
                    },
                )
            except ValueError:
                rejected = True
            assert rejected
            assert path.read_bytes() == previous
            assert consistency_cache.read(path) == source

    @staticmethod
    def test_missing_invalid_and_stale_sidecars_use_compact_results() -> None:
        """Never mix an unavailable or different checked generation."""
        snapshot = _snapshot()
        compact = coordinator.prepare_snapshot_repairs(snapshot)
        identity = next(iter(compact["consistency"]["section0_repairs"]))
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            sidecar = runtime / "data/parsed/consistency-repairs.parquet"
            sidecar.parent.mkdir(parents=True)
            with patch.object(
                server._PublicViews,
                "_dashboard",
                return_value=compact,
            ):
                client = TestClient(server.create_app(runtime))
                expected = review_repair(compact["consistency"], identity)
                assert expected is not None
                for mode in ("missing", "invalid", "stale"):
                    if mode == "invalid":
                        sidecar.write_bytes(b"broken parquet")
                    elif mode == "stale":
                        stale = copy.deepcopy(compact["consistency"])
                        stale["checked_at"] = "2026-11-04T00:05:00Z"
                        stale["section0_repairs"] = {}
                        consistency_cache.save(sidecar, {"data": stale})
                    response = client.get(
                        "/api/consistency-repair",
                        params={"aranami-action-id": identity},
                    )
                    assert response.status_code == HTTPStatus.OK
                    assert response.json()["action"] == {
                        "type": "edit_section",
                        "section": 0,
                        **expected,
                    }

    @staticmethod
    def test_failed_sidecar_write_preserves_selected_dashboard() -> None:
        """Preserve the dashboard when Parquet retention fails."""
        snapshot = _snapshot()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "dashboard.json"
            coordinator.save_dashboard_snapshot(path, snapshot)
            original = path.read_bytes()
            previous = path.with_name(
                "consistency-repairs.parquet",
            ).read_bytes()
            with (
                patch.object(
                    coordinator.consistency_cache,
                    "save",
                    side_effect=OSError("retention failed"),
                ),
                patch.object(coordinator, "save_snapshot") as save,
            ):
                rejected = False
                try:
                    coordinator.save_dashboard_snapshot(path, snapshot)
                except OSError:
                    rejected = True
                assert rejected
                save.assert_not_called()
            assert path.read_bytes() == original
            assert (
                path.with_name("consistency-repairs.parquet").read_bytes()
                == previous
            )

    @staticmethod
    def test_sidecar_replacement_invalidates_page_cache_identity() -> None:
        """Observe prepared results before a dashboard rewrite."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            views = server._PublicViews(runtime, server._ASSETS)
            original = views._page_identity()
            sidecar = runtime / "data/parsed/consistency-repairs.parquet"
            prepared = coordinator.prepare_snapshot_repairs(_snapshot())
            consistency_cache.save(sidecar, {"data": prepared["consistency"]})
            assert views._page_identity() != original

    @staticmethod
    def test_checks_pagination_queries_remain_validated() -> None:
        """Reject malformed checks overview page queries."""
        snapshot = coordinator.prepare_snapshot_repairs(_snapshot())
        with (
            TemporaryDirectory() as directory,
            patch.object(
                server._PublicViews,
                "_dashboard",
                return_value=snapshot,
            ),
        ):
            client = TestClient(server.create_app(Path(directory)))
            for query in (
                "page=0",
                "page=-1",
                "page=bad",
                "page=1&page=2",
                "other=1",
            ):
                response = client.get("/checks/?" + query)
                assert response.status_code == HTTPStatus.BAD_REQUEST

    @staticmethod
    def test_failed_dashboard_update_cannot_mix_prepared_generations() -> None:
        """Use compact fallback after a partial generation update."""
        snapshot = _snapshot()
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            coordinator.save_dashboard_snapshot(path, snapshot)
            original = path.read_bytes()
            previous = json.loads(original)
            snapshot["consistency"]["checked_at"] = "2026-11-04T00:05:00Z"
            with patch.object(
                coordinator,
                "save_snapshot",
                side_effect=OSError("dashboard retention failed"),
            ):
                rejected = False
                try:
                    coordinator.save_dashboard_snapshot(path, snapshot)
                except OSError:
                    rejected = True
                assert rejected
            assert path.read_bytes() == original
            views = server._PublicViews(runtime, server._ASSETS)
            assert views._with_consistency_repairs(previous) is previous


class TestRepairMetadata(TestCase):
    """Keep the HTTP process independent of the packed archive."""

    def setUp(self) -> None:
        """Prepare a configured but unreachable private archive."""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = Path(directory.name)
        config = self.runtime / CONFIG_PATH
        config.parent.mkdir()
        config.write_text(
            '{"schema":1,"database":"s42__aranami_project_revisions"}',
        )
        self.path = repair_metadata.dependencies(self.runtime)[-1]

    def test_only_worker_checks_the_archive(self) -> None:
        """Share one exact ownership check across pages and APIs."""
        data = _snapshot(3)
        plans = data["consistency"]["repair_inputs"]
        public, hidden, moved = plans.values()
        coordinator.save_dashboard_snapshot(
            self.runtime / "data/parsed/dashboard.json",
            _dashboard(data["consistency"]),
        )
        rows = {
            public["revision_id"]: {
                "status": "available",
                "page_id": public["talk_page_id"],
            },
            hidden["revision_id"]: {"status": "unavailable"},
            moved["revision_id"]: {
                "status": "available",
                "page_id": moved["talk_page_id"] + 1,
            },
        }
        with patch.object(
            RevisionStore, "metadata_many", return_value=rows
        ) as fetch:
            repair_metadata.prepare(self.runtime, data)
            fetch.assert_called_once_with(set(rows))
        with (
            patch.object(
                RevisionStore, "for_wiki", side_effect=AssertionError
            ),
            patch.object(
                RevisionStore, "metadata_many", side_effect=AssertionError
            ),
            patch.object(
                RevisionStore, "metadata_identity", side_effect=AssertionError
            ),
            TestClient(server.create_app(self.runtime)) as client,
        ):
            for media in ("text/html", consistency.CHECKS_HISTORY_MEDIA_TYPE):
                response = client.get("/checks/", headers={"Accept": media})
                assert response.status_code == HTTPStatus.OK
                assert public["id"] in response.text
                assert hidden["id"] not in response.text
                assert moved["id"] not in response.text
            dashboard = client.get("/api/dashboard").json()["consistency"]
            assert set(dashboard["repair_inputs"]) == {public["id"]}
            for plan in plans.values():
                response = client.get(
                    "/api/consistency-repair",
                    params={"aranami-action-id": plan["id"]},
                )
                assert response.status_code == (
                    HTTPStatus.OK if plan is public else HTTPStatus.GONE
                )
            revision_invalidations.notify(self.runtime)
            response = client.get("/api/dashboard").json()["consistency"]
            assert not response["repair_inputs"]
            assert public["id"] not in client.get("/checks/").text

    def test_incremental_reuse_and_restriction_recovery(self) -> None:
        """Reuse public owners until invalidated, then recheck them."""
        data = _snapshot(2)
        first, second = data["consistency"]["repair_inputs"].values()
        rows = {
            plan["revision_id"]: {
                "status": "available",
                "page_id": plan["talk_page_id"],
            }
            for plan in (first, second)
        }
        with patch.object(
            RevisionStore,
            "metadata_many",
            side_effect=lambda ids: {key: rows[key] for key in ids},
        ) as fetch:
            repair_metadata.prepare(self.runtime, _snapshot(1))
            fetch.assert_called_once_with({first["revision_id"]})
            fetch.reset_mock()
            repair_metadata.prepare(self.runtime, data)
            fetch.assert_called_once_with({second["revision_id"]})
            before = self.path.stat().st_ino
            fetch.reset_mock()
            repair_metadata.prepare(self.runtime, data)
            fetch.assert_not_called()
            assert self.path.stat().st_ino == before
            old = repair_metadata.reader(self.runtime)
            revision_invalidations.notify(self.runtime)
            assert not old.current()
            rows[first["revision_id"]] = {"status": "unavailable"}
            repair_metadata.prepare(self.runtime, data)
            fetch.assert_called_once_with(set(rows))
            updated = repair_metadata.reader(self.runtime)
            assert updated.unavailable(
                first["revision_id"], first["talk_page_id"]
            )
            assert not updated.unavailable(
                second["revision_id"], second["talk_page_id"]
            )
            self.path.write_text('{"schema":1,"owners":{}}')
            damaged = repair_metadata.reader(self.runtime)
            assert damaged.unavailable(
                second["revision_id"], second["talk_page_id"]
            )
            repair_metadata.prepare(self.runtime, data)
            repaired = repair_metadata.reader(self.runtime)
            assert not repaired.unavailable(
                second["revision_id"], second["talk_page_id"]
            )

            fetch.reset_mock()
            rows[first["revision_id"]] = {
                "status": "available",
                "page_id": first["talk_page_id"],
            }
            repair_metadata.prepare(self.runtime, data)
            fetch.assert_called_once_with({first["revision_id"]})
            restored = repair_metadata.reader(self.runtime)
            assert not restored.unavailable(
                first["revision_id"], first["talk_page_id"]
            )

    def test_lower_replacement_head_retires_the_repair(self) -> None:
        """Block an old proposal after a deletion changes the head."""
        data = _snapshot()
        plan = next(iter(data["consistency"]["repair_inputs"].values()))
        owner, revision = plan["talk_page_id"], plan["revision_id"]
        coordinator.save_dashboard_snapshot(
            self.runtime / "data/parsed/dashboard.json",
            _dashboard(data["consistency"]),
        )
        with patch.object(
            RevisionStore,
            "metadata_many",
            return_value={revision: {"status": "available", "page_id": owner}},
        ):
            repair_metadata.prepare(self.runtime, data)
        local = RevisionStore(self.runtime / "data/revisions")
        local.record_talk_inventory(
            [owner],
            pl.DataFrame(
                [(owner, revision - 1, True, 0, revision - 1)],
                schema=TALK_INVENTORY_SCHEMA,
                orient="row",
            ),
        )
        with TestClient(server.create_app(self.runtime)) as client:
            response = client.get(
                "/api/consistency-repair",
                params={"aranami-action-id": plan["id"]},
            )
            assert response.status_code == HTTPStatus.GONE

    def test_epoch_change_during_lookup_aborts_publication(self) -> None:
        """Reject mixed visibility if restrictions race with a build."""
        snapshot = _snapshot()
        plan = next(iter(snapshot["consistency"]["repair_inputs"].values()))

        def read(_revisions: set[int]) -> dict:
            revision_invalidations.notify(self.runtime)
            return {
                plan["revision_id"]: {
                    "page_id": plan["talk_page_id"],
                    "status": "available",
                },
            }

        with (
            patch.object(RevisionStore, "metadata_many", side_effect=read),
            self.assertRaisesRegex(  # ruff: ignore[pytest-unittest-raises-assertion] - Unittest runner.
                ValueError,
                "visibility changed",
            ),
        ):
            repair_metadata.prepare(self.runtime, snapshot)
        assert not self.path.exists()
