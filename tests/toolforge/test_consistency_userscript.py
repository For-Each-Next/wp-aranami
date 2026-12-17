"""Verify saved correction URLs, userscript assets and read-only API."""

# Protocol identities and status codes are intentionally literal.
# ruff: file-ignore[magic-value-comparison,private-member-access]

from __future__ import annotations

import json
import re
from base64 import b64decode
from gzip import decompress
from html import unescape
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient
from test_consistency_presentation import consistency_snapshot

from data.consistency import review_repair
from shared.deployment import project_version
from webservice import server
from webservice.consistency_review import repair_link
from webservice.pages import render_consistency_checks, render_maintenance
from webservice.presentation import Interface


class TestConsistencyUserscript(TestCase):
    """Keep correction handoffs exact and dependent on saved results."""

    @staticmethod
    def test_review_links_select_a_saved_action_by_digest() -> None:
        """Open the section-zero editor directly for a saved action."""
        snapshot = consistency_snapshot()
        result = snapshot["consistency"]
        repair_id = next(iter(result["section0_repairs"]))
        repair = review_repair(result, repair_id)
        assert repair is not None
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            action = repair_link(repair, interface)
            assert action is not None
            target = urlsplit(action["url"])
            assert target.scheme == "https"
            assert target.netloc == "zh.wikipedia.org"
            assert target.path == "/w/index.php"
            assert parse_qs(target.query) == {
                "title": ["Talk:Game_01"],
                "aranami-action-id": [repair_id],
                "useskin": ["monobook"],
                "safemode": ["1"],
                "action": ["edit"],
                "section": ["0"],
            }
            assert action["label"] == interface.text("consistency.review_diff")
            packet = json.loads(decompress(b64decode(action["packet"])))
            assert packet["schema"] == 2
            assert packet["action"]["id"] == repair_id
            assert packet["action"]["original_text"] == repair["original_text"]
            assert packet["action"]["text"] == repair["text"]
            assert packet["action"]["edit_summary"].endswith(
                " [[toolforge:aranami|🌀]]"
            )
        assert repair_link(None, Interface("en")) is None

    @staticmethod
    def test_pages_expose_install_link_and_only_ready_actions() -> None:
        """Offer one native download and one exact ready page action."""
        snapshot = consistency_snapshot()
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_maintenance(
                snapshot,
                {"task": ["consistency_history"]},
                locale,
            )
            interface = Interface(locale)
            assert interface.text("consistency.userscript_note") in unescape(
                output,
            )
            assert 'href="/aranami-helper.user.js"' in output
            assert output.count(' consistency-review-action"') == 1
            table, dialog = output.split("</table>", 1)
            assert "cdx-message--block cdx-message--notice" in table
            assert '<button type="button" class="cdx-button' in table
            assert "data-consistency-packet=" in table
            assert "data-consistency-detail" in table
            manual = re.search(
                r'<a href="https://zh.wikipedia.org/[^"]+section=0[^"]*" '
                r'target="_blank" rel="noopener" '
                r'class="cdx-button cdx-button--fake-button '
                r"cdx-button--fake-button--enabled cdx-button--action-default "
                r'cdx-button--weight-normal consistency-manual-link">'
                r"(.*?)</a>",
                dialog,
            )
            assert manual is not None
            label = manual.group(1)
            assert label.startswith(
                interface.text("consistency.repair.edit_manually")
            )
            assert '#link-external"></use>' in label
            assert interface.text("nav.opens_new_tab") in label
            assert re.search(
                r'<div class="consistency-code">\s*'
                f"<h5>{interface.text('consistency.repair.manual_code')}</h5>",
                output,
            )
            assert (
                '<details class="consistency-repair-diff cdx-accordion '
                'cdx-accordion--separation-none">' in output
            )
            assert 'data-copy-target="history-code-1"' in output
            assert "aranami-action-id=" in output
            assert "wpTextbox1=" not in output
            assert "wpPreview" not in output
            assert 'id="consistency-userscript-code"' not in output
            checks = render_consistency_checks(
                snapshot,
                None,
                None,
                locale,
            )
            assert 'href="/aranami-helper.user.js"' in checks
        snapshot["consistency"]["section0_repairs"] = {}
        pending = render_consistency_checks(snapshot, None, None, "en")
        assert "consistency-review-action" not in pending
        assert "consistency-repair-diff" not in pending
        assert 'href="/aranami-helper.user.js"' in pending

    @staticmethod
    def test_legacy_only_cleanup_keeps_a_standalone_edit_action() -> None:
        """Keep a ready cleanup usable without a parameter snippet."""
        snapshot = consistency_snapshot()
        for finding in snapshot["consistency"]["items"]:
            if finding.get("repair_id"):
                finding.update(
                    expected_field=None,
                    event_date=None,
                    suggested_parameters={},
                    removable_dyk_template_count=1,
                )
        snapshot["consistency"]["items"] = [
            finding
            for finding in snapshot["consistency"]["items"]
            if finding.get("repair_id")
        ]
        output = render_maintenance(
            snapshot,
            {"task": ["consistency_history"]},
            "en",
        )
        table, dialog = output.split("</table>", 1)
        assert "consistency-review-action" in table
        assert Interface("en").text("consistency.review_diff") in table
        assert "consistency-repair-actions" in dialog
        assert 'data-copy-target="history-code-1"' not in output
        assert 'class="consistency-repair-change"' in output

    @staticmethod
    def test_api_returns_only_one_validated_ready_record_without_writes() -> (
        None
    ):
        """Read saved code and guards without creating runtime files."""
        snapshot = consistency_snapshot()
        result = snapshot["consistency"]
        repair_id = next(iter(result["section0_repairs"]))
        expected = review_repair(result, repair_id)
        assert expected is not None
        legacy_summary = expected["edit_summary"]
        attributed = f"{legacy_summary} [[toolforge:aranami|🌀]]"
        selector = {"aranami-action-id": repair_id}
        with TemporaryDirectory() as directory:
            runtime = Path(directory) / "missing"
            with patch.object(
                server._PublicViews,
                "_dashboard",
                return_value=snapshot,
            ) as saved:
                client = TestClient(server.create_app(runtime))
                response = client.get(
                    "/api/consistency-repair",
                    params=selector,
                )
                assert response.status_code == HTTPStatus.OK
                action = {
                    "schema": 2,
                    "action": {
                        "type": "edit_section",
                        "section": 0,
                        **expected,
                        "edit_summary": attributed,
                    },
                }
                assert response.json() == action
                retained = result["section0_repairs"][repair_id]
                assert retained["edit_summary"] == legacy_summary
                assert saved.call_count == 1
                assert (
                    "form-action 'self'"
                    in response.headers["Content-Security-Policy"]
                )
                head = client.head(
                    "/api/consistency-repair",
                    params=selector,
                )
                assert head.status_code == HTTPStatus.OK
                assert head.content == b""
                denied = client.post(
                    "/api/consistency-repair",
                    params=selector,
                )
                assert denied.status_code == HTTPStatus.METHOD_NOT_ALLOWED
                assert saved.call_count == 2
                for summary in (
                    f"{legacy_summary} [[toolforge:aranami|🌊]]",
                    attributed,
                ):
                    retained["edit_summary"] = summary
                    assert (
                        client.get(
                            "/api/consistency-repair",
                            params=selector,
                        ).json()
                        == action
                    )
            assert not runtime.exists()

    @staticmethod
    def test_query_rejects_caller_payloads_and_duplicate_selectors() -> None:
        """Accept one lowercase SHA-256 digest before reading data."""
        repair_id = "a" * 64
        selector = "aranami-action-id="
        with (
            TemporaryDirectory() as directory,
            patch.object(server._PublicViews, "_dashboard") as saved,
        ):
            client = TestClient(server.create_app(Path(directory)))
            for query in (
                "",
                "repair=201",
                "repair=" + repair_id,
                selector,
                selector + "201",
                selector + repair_id.upper(),
                selector + repair_id[:-1],
                selector + repair_id + "a",
                selector + repair_id + "&" + selector + repair_id,
                selector + repair_id + "&text=untrusted",
                selector + repair_id + "&mode=preview",
                selector + "%FF",
            ):
                response = client.get("/api/consistency-repair?" + query)
                assert response.status_code == HTTPStatus.BAD_REQUEST
            assert saved.call_count == 0

    @staticmethod
    def test_unready_missing_or_invalid_corrections_are_unavailable() -> None:
        """Withhold missing, unfinished or invalid saved corrections."""
        snapshot = consistency_snapshot()
        result = snapshot["consistency"]
        repair_id = next(iter(result["section0_repairs"]))
        with (
            TemporaryDirectory() as directory,
            patch.object(
                server._PublicViews,
                "_dashboard",
                return_value=snapshot,
            ),
        ):
            client = TestClient(server.create_app(Path(directory)))
            unknown = client.get(
                "/api/consistency-repair",
                params={"aranami-action-id": "a" * 64},
            )
            assert unknown.status_code == HTTPStatus.NOT_FOUND
            result["section0_repairs"][repair_id]["edit_summary"] = ""
            invalid = client.get(
                "/api/consistency-repair",
                params={"aranami-action-id": repair_id},
            )
            assert invalid.status_code == HTTPStatus.NOT_FOUND
            result["section0_repairs"] = {}
            pending = client.get(
                "/api/consistency-repair",
                params={"aranami-action-id": repair_id},
            )
            assert pending.status_code == HTTPStatus.NOT_FOUND

    @staticmethod
    def test_install_asset_is_fixed_readable_and_uses_no_save_action() -> None:
        """Serve current code to both install and update URLs."""
        with TemporaryDirectory() as directory:
            client = TestClient(server.create_app(Path(directory)))
            response = client.get("/aranami-helper.user.js")
            legacy = client.get("/consistency-repair.user.js")
            assert response.status_code == HTTPStatus.OK
            assert legacy.status_code == HTTPStatus.OK
            assert legacy.content == response.content
            assert legacy.headers["ETag"] == response.headers["ETag"]
            assert response.headers["Content-Type"].startswith(
                "text/javascript",
            )
            assert "// ==UserScript==" in response.text
            versions = re.findall(
                r"^// @version[ \t]+(\S+)$",
                response.text,
                re.MULTILINE,
            )
            assert versions == [project_version()]
            assert re.findall(
                r"^// @name[ \t]+(\S+)$", response.text, re.MULTILINE
            ) == ["aranami-helper"]
            assert re.findall(
                r"^// @namespace[ \t]+(\S+)$", response.text, re.MULTILINE
            ) == ["https://aranami.toolforge.org/"]
            assert (
                re.findall(
                    r"^// @(?:download|update)URL[ \t]+(\S+)$",
                    response.text,
                    re.MULTILINE,
                )
                == ["https://aranami.toolforge.org/aranami-helper.user.js"] * 2
            )
            assert re.search(
                r"^// @match[ \t]+https://aranami\.toolforge\.org/checks/\*$",
                response.text,
                re.MULTILINE,
            )
            assert re.search(
                r"^// @match[ \t]+https://aranami\.toolforge\.org/newsletter/\*$",
                response.text,
                re.MULTILINE,
            )
            assert "@connect" not in response.text
            assert "GM_xmlhttpRequest" not in response.text
            assert "controls.diff.click()" in response.text
            assert "wpDiff" in response.text
            assert "wpPreview" not in response.text
            assert "wpSave" not in response.text
            assert (
                "form-action 'self'"
                in response.headers["Content-Security-Policy"]
            )
