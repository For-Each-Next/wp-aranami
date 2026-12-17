"""Exercise whole-list editor links in the checks tables and dialogs."""

from __future__ import annotations

import datetime as dt
import json
import re
from base64 import b64decode
from gzip import decompress
from html import unescape
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import polars as pl
from test_consistency_presentation import consistency_snapshot
from wiki_fixtures import offline_site

from data.consistency import valid_list_repair
from shared.review_sources import QUALITY_LISTS
from tasks.zhwiki import consistency_lists as lists
from updater.edit_summary import MAX_EDIT_SUMMARY_BYTES
from webservice.browser import browser_document
from webservice.pages import render_consistency_checks, render_maintenance
from webservice.presentation import Interface


def _example(operation: str) -> dict:
    """Return one checked entry on the project's good-article list."""
    result = consistency_snapshot()["consistency"]
    finding = result["items"][0]
    result["items"] = [finding]
    finding.update(
        id="a" * 64,
        check_id="project_list_ga",
        checked_title=QUALITY_LISTS["ga"],
        kind="project_list_missing"
        if operation == "add"
        else "project_list_extra",
        assessment_class="C" if operation == "remove" else "GA",
        list_repair={
            "operation": operation,
            "page_id": 123,
            "timestamp": finding["checked_timestamp"],
            "sha256": "b" * 64,
            "grade": "GA",
            "listed_title": {
                "redirect": "Old title",
                "add": None,
                "remove": finding["title"],
            }[operation],
            "date": "2026-08-01",
            "sections": [],
        },
    )
    assert valid_list_repair(finding)
    return {"consistency": result}


def _packet(markup: str) -> dict:
    """Return the only script handoff embedded in a table or dialog."""
    (encoded,) = re.findall(r'data-consistency-packet="([^"]+)"', markup)
    return json.loads(decompress(b64decode(encoded)))


def _mixed_lists(redirects: set[str]) -> dict:
    """Return ten obsolete GA entries and two earlier FA aliases."""
    fa, _, ga, _ = lists.LIST_CONTRACTS
    now = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
    read = Mock(site=offline_site())
    revisions = {fa.title: 202, ga.title: 201}
    read.sources = {
        title: {
            "url": f"https://zh.wikipedia.org/w/index.php?oldid={revision}"
        }
        for title, revision in revisions.items()
    }
    read.revision_id.side_effect = revisions.get
    read.source_page_ids = {fa.title: 124, ga.title: 123}
    read.source_timestamps = dict.fromkeys(revisions, now)
    read.source_redirects = redirects
    read.resolve_page_id.side_effect = {"Old": 1, "Other": 11}.get
    read.resolve.side_effect = {"Old": "Game 1", "Other": "Game 11"}.get
    date = "<small>\uff082026-08-01\uff09</small>\n"
    read.side_effect = {
        fa.title: (
            "== 当前典范条目 ==\n"
            f"# {{{{icon|FA}}}} [[:Old]]{date}"
            f"# {{{{icon|FA}}}} [[:Other]]{date}"
            "== 当前特色列表 ==\n"
            "# {{icon|FL}} \uff08無\uff09\n"
        ),
        ga.title: "== 当前优良条目 ==\n"
        + "".join(
            f"# {{{{icon|GA}}}} [[:Game {index}]]{date}"
            for index in range(1, 11)
        ),
    }.get
    members = pl.DataFrame({
        "page_id": range(1, 12),
        "full_title": [f"Game {index}" for index in range(1, 12)],
        "page_namespace": 0,
        "page_is_redirect": 0,
        "pa_class": ["FA", *(["C"] * 9), "FA"],
    })
    with (
        patch.object(lists, "LIST_CONTRACTS", (fa, ga)),
        patch.object(lists, "collect_quarter_check", return_value=([], {})),
    ):
        items, checks = lists.collect_list_checks(read, members, now=now)
    snapshot = _example("remove")
    snapshot["consistency"].update(items=items, checks=checks[:-1])
    return snapshot


class TestProjectListRepairs(TestCase):
    """Keep the checked list and reader choices in both views."""

    @staticmethod
    def test_redirects_keep_existing_detail_links_and_overview_rows() -> None:
        """Keep a mixed article's link and all ten old overview rows."""
        previous = render_consistency_checks(
            _mixed_lists(set()), None, None, "en"
        )
        current = _mixed_lists({"Old", "Other"})
        overview = render_consistency_checks(current, None, None, "en")
        details = re.compile(r'id="(consistency-[a-f0-9]{16}-details)"')
        expected_rows = 10
        assert len(details.findall(previous)) == expected_rows
        assert details.findall(overview) == details.findall(previous)
        assert "Choose list" in overview
        assert "Game 11" not in overview
        full = render_maintenance(
            current,
            {"task": ["consistency_project_list_extra"], "limit": ["20"]},
            "en",
        )
        assert "Game 11" in full

    @staticmethod
    def test_direct_actions_open_full_checked_list_with_summary() -> None:
        """Pair each action with a manual link and exact evidence."""
        for operation, summary in (
            ("add", "+[[Game 01]]"),
            ("remove", "-[[Game 01]]"),
            ("redirect", "[[Old title]] → [[Game 01]]"),
        ):
            snapshot = _example(operation)
            (finding,) = snapshot["consistency"]["items"]
            table, dialog = render_consistency_checks(
                snapshot, None, None, "zh-hant"
            ).split("</table>", 1)
            packet = _packet(table)
            assert packet == _packet(dialog)
            attributed = summary + " [[toolforge:aranami|🌀]]"
            assert packet == {
                "schema": 2,
                "action": {
                    **finding["list_repair"],
                    "type": "edit_project_list",
                    "id": finding["id"],
                    "title": finding["checked_title"],
                    "article": finding["title"],
                    "revision_id": finding["checked_revision"],
                    "edit_summary": attributed,
                },
            }
            assert attributed in dialog
            assert finding["checked_url"] in dialog
            assert finding["checked_title"] in dialog
            assert finding["source_url"] in dialog
            if operation == "redirect":
                assert "Old title" in table
            (target,) = re.findall(r'data-consistency-open="([^"]+)"', table)
            expected = {"title": [QUALITY_LISTS["ga"]], "action": ["edit"]}
            assert parse_qs(urlsplit(unescape(target)).query) == {
                **expected,
                "aranami-action-id": [finding["id"]],
                "useskin": ["monobook"],
                "safemode": ["1"],
            }
            (manual,) = re.findall(r'href="([^"]+action=edit)"', dialog)
            assert parse_qs(urlsplit(unescape(manual)).query) == expected

    @staticmethod
    def test_summary_links_compatible_signed_review() -> None:
        """Use matching GAN and GAR decisions in the summary."""
        for operation, symbol, activity, result, closed, label in (
            ("add", "+", None, "passed", "2026-08-01T13:56:00Z", "GAN"),
            ("remove", "-", "gar", "failed", "2026-10-23T13:56:00Z", "GAR"),
        ):
            snapshot = _example(operation)
            review = {
                "title": "Game 01",
                "review_type": "gan",
                "activity_kind": activity,
                "result": result,
                "closed_at": closed,
                "source_url": (
                    "https://zh.wikipedia.org/wiki/"
                    "Special%3APermanentLink/11#Review_2"
                ),
            }
            unrelated = {**review, "title": "Game 02"}
            future = {**review, "closed_at": "2026-11-04T00:00:00Z"}
            snapshot["reviews"] = {"closed_items": [unrelated, future, review]}
            output = render_consistency_checks(snapshot, None, None, "en")
            summary = _packet(output.split("</table>", 1)[0])["action"][
                "edit_summary"
            ]
            assert summary == (
                f"{symbol}[[Game 01]] "
                f"([[Special:PermanentLink/11#Review_2|{label}]]) "
                "[[toolforge:aranami|🌀]]"
            )
            snapshot["reviews"]["closed_items"].append({
                **review,
                "source_url": review["source_url"].replace("/11#", "/12#"),
            })
            output = render_consistency_checks(snapshot, None, None, "en")
            summary = _packet(output.split("</table>", 1)[0])["action"][
                "edit_summary"
            ]
            assert summary == f"{symbol}[[Game 01]] [[toolforge:aranami|🌀]]"

    @staticmethod
    def test_missing_date_and_section_open_localized_dialog() -> None:
        """Keep each input tied to its action in both views."""
        snapshot = _example("add")
        (finding,) = snapshot["consistency"]["items"]
        plan = finding["list_repair"]
        plan.update(date=None, sections=["公司", "研發 & 發行"])
        assert valid_list_repair(finding)
        params = {"task": ["consistency_project_list_missing"]}
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            native = render_maintenance(snapshot, params, locale)
            with browser_document("/checks/?render=html", data_only=True):
                data = render_maintenance(snapshot, params, locale)
                overview = render_consistency_checks(
                    snapshot, None, None, locale
                )
            fragment = json.loads(data)["context"]["findings_html"]
            assert fragment in native
            context = json.loads(overview)["context"]
            (section,) = context["consistency_sections"]
            assert _packet(section["html"]) == _packet(fragment)
            table, dialog = fragment.split("</table>", 1)
            assert "data-consistency-open=" not in table
            _, action = table.split('class="consistency-action-cell"')
            assert "data-consistency-detail" in action
            assert "data-project-list-repair" in dialog
            assert "required data-project-list-date" in dialog
            assert "data-project-list-section required" in dialog
            assert '<option value="">' in dialog
            assert 'value="研發 &amp; 發行"' in dialog
            for label in ("list_add", "list_date", "list_section"):
                assert interface.text("consistency.repair." + label) in dialog
            assert _packet(dialog)["action"]["date"] is None

    @staticmethod
    def test_unavailable_plans_keep_only_verified_list_editor() -> None:
        """Allow manual review on known lists without a proposal."""
        snapshot = _example("remove")
        (finding,) = snapshot["consistency"]["items"]
        del finding["list_repair"]
        output = render_consistency_checks(snapshot, None, None, "en")
        assert "action=edit" in output
        assert "data-consistency-open=" not in output
        finding["checked_title"] = "WikiProject:Other"
        output = render_consistency_checks(snapshot, None, None, "en")
        assert "action=edit" not in output

    @staticmethod
    def test_grouped_lists_keep_actions_with_their_own_cards() -> None:
        """Require an explicit choice between two checked lists."""
        snapshot = _example("remove")
        rows = snapshot["consistency"]["items"]
        (first,) = rows
        second = {
            **first,
            "id": "b" * 64,
            "check_id": "project_list_fa",
            "checked_title": QUALITY_LISTS["fa"],
            "checked_revision": 202,
            "checked_url": "https://zh.wikipedia.org/w/index.php?oldid=202",
            "list_repair": {
                **first["list_repair"],
                "grade": "FA",
                "page_id": 124,
            },
        }
        assert valid_list_repair(second)
        rows.append(second)
        table, dialog = render_consistency_checks(
            snapshot, None, None, "en"
        ).split("</table>", 1)
        assert "Choose list" in table
        assert "data-consistency-open=" not in table
        assert "Appearance date" not in dialog
        _, *cards = dialog.split('class="consistency-card"')
        for card, finding in zip(cards, rows, strict=True):
            title = finding["checked_title"]
            assert title.rpartition("/")[2] in table
            assert finding["checked_url"] in card
            assert _packet(card)["action"]["title"] == title

    @staticmethod
    def test_long_titles_preserve_whole_summary_links() -> None:
        """Use a short link for an over-budget multibyte title."""
        snapshot = _example("add")
        (finding,) = snapshot["consistency"]["items"]
        finding["title"] = "遊" * 85
        assert valid_list_repair(finding)
        output = render_consistency_checks(snapshot, None, None, "en")
        packet = _packet(output.split("</table>", 1)[0])
        summary = packet["action"]["edit_summary"]
        assert len(summary.encode()) <= MAX_EDIT_SUMMARY_BYTES
        assert summary == (
            "+[[Special:Redirect/page/1]] [[toolforge:aranami|🌀]]"
        )
