"""Exercise the inline repair preview against saved source proposals."""

from __future__ import annotations

from dataclasses import replace
from html import unescape
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient
from test_consistency_presentation import consistency_snapshot

from data.consistency import repair_identity
from data.revisions import RevisionStore
from webservice import server
from webservice.consistency import ChecksView
from webservice.pages import render_consistency_checks
from webservice.presentation import Interface


def _history_finding(snapshot: dict) -> dict:
    """Keep one linked finding from the shared fixture.

    Returns:
        The finding associated with the checked source proposal.
    """
    result = snapshot["consistency"]
    finding = next(item for item in result["items"] if item.get("repair_id"))
    result["items"] = [finding]
    return finding


def _plan(
    snapshot: dict,
    original: str,
    proposed: str,
    history: str | None,
    **fields: object,
) -> None:
    """Associate new checked source with the fixture's finding."""
    result = snapshot["consistency"]
    finding = _history_finding(snapshot)
    previous = result["repair_inputs"][finding["repair_id"]]
    position = original.index(history) if history else 0
    saved = {
        **previous,
        "original_text": original,
        "history_template": {
            "start": position,
            "end": position + len(history),
            "text": history,
        }
        if history
        else None,
        **fields,
    }
    identity = repair_identity(saved)
    saved["id"] = finding["repair_id"] = identity
    result["repair_inputs"] = {identity: saved}
    result["section0_repairs"] = {
        identity: {
            "text": proposed,
            "edit_summary": "Update Article history.",
        },
    }


def _preview(snapshot: dict) -> dict:
    """Render the history worklist's selected card.

    Returns:
        The card's localized repair preview.
    """
    view = ChecksView.from_snapshot(snapshot)
    return next(
        view.findings(view.worklists.groups["history"], Interface("en"))
    )["repair_preview"]


class TestConsistencyPreview(TestCase):
    """Keep exact changes visible and older hints advisory."""

    @staticmethod
    def test_removed_lone_pipe_has_an_empty_value_label() -> None:
        """Distinguish a blank anonymous value from an absent one."""
        snapshot = consistency_snapshot()
        before = "{{ArticleHistory\n|\n|currentstatus=GA\n}}"
        after = (
            "{{ArticleHistory\n|currentstatus=GA\n|maindateGA=2026-10-30\n}}"
        )
        _plan(snapshot, before, after, before)
        preview = _preview(snapshot)
        assert preview["action"]
        change = preview["changes"][0]
        assert change["label"] == "Remove the 1 parameter"
        assert (change["before"]["code"], change["after"]["code"]) == (
            "",
            None,
        )
        output = render_consistency_checks(snapshot, None, None, "en")
        assert "Empty value" in output
        assert "Parameter absent" in output

    @staticmethod
    def test_prepare_field_changes_with_surrounding_reordering() -> None:
        """Compare the verified alias after other source moves."""
        snapshot = consistency_snapshot()
        before = (
            "{{Template:ArticleHistory|currentstatus=GA|maindateGA=2020-03-04"
            "|dykdate=2026-09-05|dykentry= }}"
        )
        after = (
            "{{Template:ArticleHistory\n"
            "| currentstatus = GA\n"
            "| maindateGA    = <!-- 2020-03-04, --> 2026-10-30\n"
            "| dyk1date      = 2026-09-05\n"
            "}}"
        )
        prefix = "<!-- Unrelated source: {{Template:ArticleHistory}} -->\n"
        banner = "{{Talk header|example={{Template:ArticleHistory}}}}\n"
        _plan(
            snapshot,
            banner + prefix + before,
            prefix + after + "\n" + banner,
            before,
            parameters={
                "maindateGA": "2020-03-04, 2026-10-30",
                "dyk1date": "2026-09-05",
            },
            obsolete_parameters=["dykdate", "dykentry"],
        )
        preview = _preview(snapshot)
        pairs = {
            row["label"]: (row["before"].get("code"), row["after"].get("code"))
            for row in preview["changes"]
        }
        assert pairs == {
            "Add the dyk1date parameter": (None, "2026-09-05"),
            "Change the maindateGA parameter": (
                "2020-03-04",
                "<!-- 2020-03-04, --> 2026-10-30",
            ),
            "Remove the dykdate parameter": ("2026-09-05", None),
            "Remove the dykentry parameter": ("", None),
        }
        assert not preview["detail_url"]
        output = render_consistency_checks(snapshot, None, None, "en")
        assert "Empty value" in output
        assert "Parameter absent" in output
        assert "&lt;!-- 2020-03-04, --&gt; 2026-10-30" in output
        assert "Unrelated source" not in output
        assert "Talk header" not in output

    @staticmethod
    def test_literal_delta_shows_notice_conversion() -> None:
        """Show the move of ITN data to the history template."""
        snapshot = consistency_snapshot()
        old_notice = (
            "{{ITNtalk|date=2026-11-24|link=Special:PermanentLink/95787947}}"
        )
        new_history = (
            "{{Article history\n"
            "| itn1date = 2026-11-24\n"
            "| itn1link = Special:PermanentLink/95787947\n"
            "}}"
        )
        _plan(
            snapshot,
            old_notice + "\n<!-- keep this -->\n",
            new_history + "\n<!-- keep this -->\n",
            None,
            parameters={
                "itn1date": "2026-11-24",
                "itn1link": "Special:PermanentLink/95787947",
            },
            legacy_itn_templates=[
                {"start": 0, "end": len(old_notice), "text": old_notice}
            ],
        )
        preview = _preview(snapshot)
        assert "remove the older notices" in preview["description"]
        assert preview["changes"] == [
            {
                "label": "Insert source",
                "before": {
                    "label": "Checked source",
                    "empty": "No source lines at this position",
                },
                "after": {
                    "label": "Proposed source · lines 1\N{EN DASH}4",
                    "code": new_history,
                    "shortened": False,
                },
            }
        ]

    @staticmethod
    def test_large_literal_delta_is_an_escaped_excerpt() -> None:
        """Keep the full section in the guarded edit response."""
        snapshot = consistency_snapshot()
        before = "{{Article history|currentstatus=GA|dyk1entry=Earlier hook}}"
        after = (
            "{{Article history|currentstatus=GA|maindateGA=2026-10-30"
            "|dyk1entry=<script>alert(1)</script>"
            + " long hook" * 100
            + " end of hook}}"
        )
        extensive = "<!-- retained body -->\n" * 1_500
        original = "{{Talk header}}\n" + before + "\n" + extensive
        proposed = after + "\n{{Talk header}}\n" + extensive
        _plan(snapshot, original, proposed, before)
        preview = _preview(snapshot)
        assert preview["detail_url"]
        assert preview["action"]
        output = render_consistency_checks(snapshot, None, None, "en")
        assert "These excerpts are shortened" in output
        assert "Add the maindateGA parameter" in output
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in output
        assert "<script>alert(1)" not in output
        assert "end of hook" not in output
        assert "retained body" not in output
        with (
            TemporaryDirectory() as directory,
            patch.object(
                server._PublicViews,  # ruff: ignore[private-member-access]
                "_dashboard",
                return_value=snapshot,
            ),
        ):
            runtime = Path(directory)
            client = TestClient(server.create_app(runtime))
            complete = client.get(preview["detail_url"])
            assert complete.status_code == HTTPStatus.OK
            assert complete.headers["Cache-Control"] == "no-store"
            assert "Complete Article history comparison" in complete.text
            assert "Earlier hook" in complete.text
            assert "end of hook" in complete.text
            assert "Talk header" not in complete.text
            assert "retained body" not in complete.text
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in complete.text
            assert "<script>alert(1)" not in complete.text
            assert "aranami-action-id=" in complete.text
            assert "action=submit&amp;section=0" in complete.text
            assert 'id="consistency-repair"' in complete.text
            assert 'href="#consistency-repair"' in complete.text
            response = client.get(
                "/api/consistency-repair",
                params={
                    "aranami-action-id": _history_finding(snapshot)[
                        "repair_id"
                    ],
                },
            )
            assert response.status_code == HTTPStatus.OK
            action = response.json()["action"]
            assert action["original_text"] == original
            assert action["text"] == proposed

            revisions = RevisionStore.for_wiki(runtime, "zhwiki")
            revisions.unavailable(201)
            response = client.get(preview["detail_url"])
            assert response.status_code == HTTPStatus.GONE
            assert (
                "The checked revision changed or is unavailable"
                in response.text
            )
            assert "end of hook" not in response.text
            assert "aranami-action-id=" not in response.text

            missing = client.get("/checks/?repair=" + "a" * 64)
            assert missing.status_code == HTTPStatus.NOT_FOUND
            assert "This proposal is unavailable" in missing.text

    @staticmethod
    def test_banner_only_repair_keeps_the_editor_action() -> None:
        """Skip the unchanged Article history in a banner repair."""
        snapshot = consistency_snapshot()
        previous = "WikiProject Electronic games"
        corrected = "WikiProject Video games"
        original = f"{{{{{previous}|class=GA}}}}\n{{{{Article history}}}}"
        proposed = original.replace(previous, corrected)
        _plan(
            snapshot,
            original,
            proposed,
            None,
            parameters={},
            banner_parameter_edits=[
                {
                    "name": previous,
                    "replacement": corrected,
                    "span": {
                        "start": 2,
                        "end": 2 + len(previous),
                        "text": previous,
                    },
                }
            ],
        )
        finding = _history_finding(snapshot)
        finding.update(
            kind="banner_parameters",
            expected_template=corrected,
            expected_field=f"{previous} → {corrected}",
        )
        preview = _preview(snapshot)
        assert preview["action"]
        assert not preview["changes"]
        assert not preview["detail_url"]

    @staticmethod
    def test_expired_and_incomplete_repairs_keep_manual_source() -> None:
        """Retire the action while keeping advisory wikitext."""
        snapshot = consistency_snapshot()
        _history_finding(snapshot)
        view = replace(
            ChecksView.from_snapshot(snapshot), heads={101: (202, True)}
        )
        output = render_consistency_checks(view, None, None, "en")
        assert "Fresh check needed" in output
        assert "aranami-action-id" not in output
        assert "2026-10-30" in output
        assert "Edit manually" in output
        snapshot["consistency"]["section0_repairs"] = {}
        preview = _preview(snapshot)
        assert preview["heading"] == "Suggested manual edit"
        assert preview["changes"] == []
        assert preview["action"] is None
        assert parse_qs(urlsplit(preview["manual_url"]).query) == {
            "action": ["submit"],
            "section": ["0"],
            "title": ["Talk:Game_01"],
        }

    @staticmethod
    def test_unsupported_history_context_keeps_only_manual_review() -> None:
        """Offer manual review when additional context is necessary."""
        snapshot = consistency_snapshot()
        finding = _history_finding(snapshot)
        finding["suggested_parameters_available"] = False
        snapshot["consistency"]["section0_repairs"] = {}
        output = unescape(
            render_consistency_checks(snapshot, None, None, "en")
        )
        assert (
            "Multiple Article history templates require manual review."
            in output
        )
        assert "Edit manually" in output
        assert "data-copy-target=" not in output
        assert 'consistency-review-action"' not in output
