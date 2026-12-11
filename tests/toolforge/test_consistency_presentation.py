"""Verify saved evidence in localized maintenance worklists."""

# Fixture rows deliberately exercise every source kind together.
# ruff: file-ignore[manual-list-comprehension]

from __future__ import annotations

from copy import deepcopy
from html import unescape
from unittest import TestCase

from data.consistency import repair_identity
from webservice.consistency import consistency_groups, finding_details
from webservice.pages import (
    render_consistency_checks,
    render_maintenance,
)
from webservice.presentation import Interface


def consistency_snapshot() -> dict:
    """Build independent evidence with every supported finding kind.

    Returns:
        Saved observations suitable for offline rendering and browsing.
    """
    stamp = "2026-11-03T00:05:00Z"
    kinds = (
        "nomination_banner",
        "award_template",
        "homepage_history",
        "project_list_missing",
        "project_list_extra",
    )
    items = []
    for number in range(1, 14):
        for kind in kinds:
            items.append({
                "id": f"{kind}:{number}",
                "page_id": number,
                "kind": kind,
                "check_id": "gan",
                "title": f"Game {number:02}",
                "url": f"https://zh.wikipedia.org/wiki/Game_{number}",
                "talk_url": f"https://zh.wikipedia.org/wiki/Talk:Game_{number}",
                "source_title": "Wikipedia:優良條目候選",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=101",
                "source_revision": 101,
                "source_timestamp": "2026-11-02T12:00:00Z",
                "checked_title": f"Talk:Game {number:02}",
                "checked_url": (
                    "https://zh.wikipedia.org/w/index.php?"
                    f"oldid={200 + number}"
                ),
                "checked_revision": 200 + number,
                "checked_timestamp": "2026-11-02T14:00:00Z",
                "observed_at": stamp,
                "expected_template": "ArticleHistory"
                if kind == "homepage_history"
                else "GAN",
                "expected_field": "maindateGA"
                if kind == "homepage_history"
                else None,
                "event_date": "2026-10-30"
                if kind == "homepage_history"
                else None,
                "assessment_class": "优良",
                "assessment_importance": "高",
            })
    milestone = deepcopy(items[0])
    milestone.update(
        id="quarterly:2026-09-30",
        page_id=99,
        kind="quarterly_statistics_missing",
        check_id="quarterly_challenge",
        target_type="project",
        title="WikiProject:电子游戏/里程碑/基础条目扩充挑战",
        url="https://zh.wikipedia.org/wiki/WikiProject:电子游戏/里程碑/基础条目扩充挑战",
        talk_url="https://zh.wikipedia.org/wiki/WikiProject_talk:电子游戏/里程碑/基础条目扩充挑战",
        expected_template="",
        expected_field=None,
        event_date="2026-09-30",
        assessment_class=None,
        assessment_importance=None,
        suggested_values={
            "fa": 10,
            "ga": 20,
            "b": 30,
            "c": 40,
            "start": 50,
            "stub": 0,
            "top": 5,
            "high": 15,
            "total": 150,
            "start_percentage": 100.0,
            "quality_index": 5.73,
            "en_total": None,
        },
        suggested_snapshot={"snapshot_date": "2026-09-30"},
    )
    items.append(milestone)
    original = "<!-- keep -->\n{{Article history|currentstatus=GA}}\n"
    history = "{{Article history|currentstatus=GA}}"
    start = original.index(history)
    repair = {
        "page_id": 1,
        "talk_page_id": 101,
        "title": "Talk:Game 01",
        "revision_id": 201,
        "timestamp": "2026-11-02T14:00:00Z",
        "original_text": original,
        "history_template": {
            "start": start,
            "end": start + len(history),
            "text": history,
        },
        "legacy_dyk_templates": [],
        "parameters": {"maindateGA": "2026-10-30"},
        "obsolete_parameters": [],
    }
    repair["id"] = repair_identity(repair)
    for item in items:
        if item["kind"] == "homepage_history" and item["page_id"] == 1:
            item["repair_id"] = repair["id"]
    return {
        "consistency": {
            "schema": 1,
            "wiki": "zhwiki",
            "project": "电子游戏",
            "checked_at": stamp,
            "items": items,
            "checks": [
                {"check_id": "gan", "status": "complete"},
                {"check_id": "fac", "status": "unavailable"},
                {"check_id": "pr", "status": "unsupported"},
            ],
            "sources": [],
            "repair_inputs": {repair["id"]: repair},
            "section0_repairs": {
                repair["id"]: {
                    "text": original.replace(
                        "|currentstatus=GA",
                        "|currentstatus=GA|maindateGA=2026-10-30",
                    ),
                    "edit_summary": "Update recorded homepage appearances.",
                },
            },
        },
    }


class TestConsistencyPresentation(TestCase):
    """Keep findings localized and separate from unknown data."""

    @staticmethod
    def test_project_quality_history_has_a_localized_checks_group() -> None:
        """Link missing review actions to their checked revisions."""
        snapshot = consistency_snapshot()
        finding = dict(snapshot["consistency"]["items"][0])
        finding.update(
            kind="quality_history",
            check_id="quality_history",
            expected_template="Article history",
            expected_field="BPAR",
            assessment_class="乙上",
            event_date=None,
        )
        snapshot["consistency"]["items"] = [finding]
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            output = render_consistency_checks(snapshot, None, None, locale)
            assert interface.text("consistency.task.quality_history") in output
            assert interface.text(
                "consistency.finding.quality_history",
                template="Article history",
                field="BPAR",
            ) in unescape(output)
            assert finding["talk_url"] in output
            assert finding["checked_url"].replace("&", "&amp;") in output

    @staticmethod
    def test_every_kind_has_native_localized_worklist_and_evidence() -> None:
        """Expose exact source links with observed times."""
        snapshot = consistency_snapshot()
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            for kind in (
                "nomination",
                "award",
                "history",
                "project_list_missing",
                "project_list_extra",
            ):
                output = render_maintenance(
                    snapshot,
                    {"task": [f"consistency_{kind}"]},
                    locale,
                )
                assert interface.text(f"consistency.task.{kind}") in output
                assert (
                    '<div class="consistency-findings consistency-cards '
                    'consistency-history-cards">'
                    if kind == "history"
                    else '<ul class="consistency-findings consistency-cards">'
                ) in output
                assert '<table class="maintenance-table' not in output
                assert (
                    'href="https://zh.wikipedia.org/wiki/Talk:Game_1"'
                    in output
                )
                assert (
                    'href="https://zh.wikipedia.org/w/index.php?oldid=101"'
                    in output
                )
                checked = (
                    'href="https://zh.wikipedia.org/w/index.php?oldid=201"'
                )
                assert (checked in output) == (kind != "history")
                assert 'datetime="2026-11-03T00:05:00' in output
                assert 'method="post"' not in output
                assert 'id="maintenance-consistency"' in output

    @staticmethod
    def test_article_grouping_keeps_all_findings_before_pagination() -> None:
        """Keep repeated findings together and filter all rows."""
        snapshot = consistency_snapshot()
        duplicate = deepcopy(snapshot["consistency"]["items"][0])
        duplicate.update(id="other", expected_template="FAC")
        snapshot["consistency"]["items"].append(duplicate)
        groups = consistency_groups(snapshot, Interface("en"))
        nomination = groups[0]
        assert nomination["count"] == 13  # ruff: ignore[magic-value-comparison]
        assert len(nomination["items"][0]["consistency"]) == 2  # ruff: ignore[magic-value-comparison]
        output = render_maintenance(
            snapshot,
            {"task": ["consistency_nomination"], "q": ["Game 13"]},
            "en",
        )
        assert "Game 13" in output
        assert ">Game 01<" not in output
        assert 'name="q"' in output

    @staticmethod
    def test_overview_groups_independent_consistency_findings() -> None:
        """List issues without inserting consistency category cards."""
        snapshot = consistency_snapshot()
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            output = render_consistency_checks(snapshot, None, None, locale)
            assert output.count('class="consistency-group"') == 6  # ruff: ignore[magic-value-comparison]
            assert '<article class="consistency-card"' in output
            assert 'class="ui-card consistency-group"' not in output
            assert output.count('<ul class="consistency-findings ') == 5  # ruff: ignore[magic-value-comparison]
            assert output.count(' consistency-history-cards"') == 1
            assert '<ol class="consistency-findings ' not in output
            assert '<table class="maintenance-table' not in output
            assert interface.text("consistency.heading") in output
            article = 'href="https://zh.wikipedia.org/wiki/Game_1"'
            assert output.count(article) == 5  # ruff: ignore[magic-value-comparison]
            assert (
                'href="/checks/?task=consistency_nomination&amp;lang='
                + locale
                + '"'
            ) in output
            nomination = output.split('id="consistency_nomination"', 1)[1]
            nomination = nomination.split("</section>", 1)[0]
            assert ">Game 10<" in nomination
            assert ">Game 11<" not in nomination
            assert 'datetime="2026-11-03T00:05:00Z"' in output
            assert 'datetime="2026-11-02T17:33:00Z"' not in output

    @staticmethod
    def test_quarterly_hints_keep_project_pages_and_unknown_metrics() -> None:
        """Keep project-page hints separate from article assessments."""
        snapshot = consistency_snapshot()
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            output = render_maintenance(
                snapshot,
                {"task": ["consistency_quarterly"]},
                locale,
            )
            assert interface.text("consistency.quarter_end") in output
            assert interface.text("consistency.snapshot_note") in output
            assert 'class="consistency-unknown"' in output
            assert "100.0%" in output
            assert ">5.73</dd>" in output
            assert ">0</dd>" in output
            assert interface.text("consistency.unknown") in output
            assert (
                f">{interface.text('assessment.class.Unassessed')}</td>"
                not in output
            )
            assert 'datetime="2026-09-30"' in output

    @staticmethod
    def test_filtered_empty_does_not_claim_no_global_findings() -> None:
        """Keep empty filters distinct from empty evidence."""
        output = render_maintenance(
            consistency_snapshot(),
            {"task": ["consistency_nomination"], "q": ["no matching title"]},
            "en",
        )
        interface = Interface("en")
        assert interface.text("backlog.empty") in output
        assert interface.text("consistency.empty") not in output

    @staticmethod
    def test_unknown_coverage_is_distinct_from_completed_empty_checks() -> (
        None
    ):
        """Keep unavailable checks explicit without saved findings."""
        snapshot = consistency_snapshot()
        snapshot["consistency"]["items"] = []
        output = render_consistency_checks(snapshot, None, None, "en")
        assert "1 complete · 1 unavailable · 1 unsupported" in output
        assert "No discrepancies in completed checks." in output
        missing = render_consistency_checks(None, None, None, "en")
        assert "No check records yet." in missing
        assert "No discrepancies" not in missing

    @staticmethod
    def test_unknown_revisions_and_hostile_template_text_remain_honest() -> (
        None
    ):
        """Escape text without inventing revision provenance."""
        snapshot = consistency_snapshot()
        item = snapshot["consistency"]["items"][0]
        item.update(
            expected_template="GAN<script>alert(1)</script>",
            checked_revision=None,
            checked_timestamp=None,
        )
        snapshot["consistency"]["items"] = [item]
        output = render_maintenance(
            snapshot,
            {"task": ["consistency_nomination"]},
            "en",
        )
        assert "GAN&lt;script&gt;alert(1)&lt;/script&gt;" in output
        assert ">Checked page</a>" in output
        assert ">Checked revision</a>" not in output

    @staticmethod
    def test_homepage_dates_are_consolidated_sorted_and_copyable() -> None:
        """Keep one numbered article with every source and date."""
        snapshot = consistency_snapshot()
        original = next(
            row
            for row in snapshot["consistency"]["items"]
            if row["kind"] == "homepage_history"
        )
        rows = []
        for number, field, day in (
            (1, "maindateGA", "2019-02-04"),
            (1, "maindateGA", "2026-10-31"),
            (1, "maindateFA", "2026-11-01"),
            (2, "maindateGA", "2026-11-02"),
        ):
            finding = deepcopy(original)
            finding.update(
                id=f"{number}:{field}:{day}",
                page_id=number,
                title=f"Game {number:02}",
                url=f"https://zh.wikipedia.org/wiki/Game_{number}",
                expected_field=field,
                event_date=day,
                source_url=f"https://zh.wikipedia.org/wiki/Source/{day}",
            )
            rows.append(finding)
        snapshot["consistency"]["items"] = rows
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            output = render_consistency_checks(snapshot, None, None, locale)
            assert output.index(">Game 02<") < output.index(">Game 01<")
            assert output.count(">Game 01<") == 1
            assert (
                '<div class="consistency-findings consistency-cards '
                'consistency-history-cards">'
            ) in output
            assert '<span class="consistency-ordinal">1.</span>' in output
            assert '<span class="consistency-ordinal">2.</span>' in output
            assert '<ol class="consistency-findings ' not in output
            assert '<ul class="consistency-findings ' not in output
            assert (
                " | maindateFA = 2026-11-01\n | maindateGA = 2026-10-31"
            ) in output
            assert " | maindateGA = 2019-02-04" not in output
            assert " | maindateGA2" not in output
            assert 'datetime="2019-02-04"' in output
            assert "<code>maindateFA</code>" in output
            assert "<code>maindateGA</code>" in output
            assert (
                'href="https://zh.wikipedia.org/wiki/Source/2019-02-04"'
                in output
            )
            assert interface.text("consistency.copy_code") in output
            assert 'data-copy-target="history-code-1"' in output
            assert (
                '<pre id="history-code-1" class="wikitext-preview"' in output
            )
            assert "<textarea" not in output
            assert 'method="post"' not in output
            filtered = render_maintenance(
                snapshot,
                {"task": ["consistency_history"]},
                locale,
            )
            assert filtered.index(">Game 02<") < filtered.index(">Game 01<")
            assert filtered.count(">Game 01<") == 1
            assert (
                '<div class="consistency-findings consistency-cards '
                'consistency-history-cards">' in filtered
            )
            assert '<span class="consistency-ordinal">1.</span>' in filtered
            assert '<span class="consistency-ordinal">2.</span>' in filtered
            assert '<ol class="consistency-findings ' not in filtered
            assert '<ul class="consistency-findings ' not in filtered

    @staticmethod
    def test_homepage_numbering_continues_on_later_pages() -> None:
        """Keep direct-card ordinals after sorting and pagination."""
        snapshot = consistency_snapshot()
        snapshot["consistency"]["items"] = [
            row
            for row in snapshot["consistency"]["items"]
            if row["kind"] == "homepage_history"
        ]
        for index, finding in enumerate(snapshot["consistency"]["items"]):
            finding["event_date"] = f"2026-10-{index + 1:02}"
            finding["expected_field"] = "maindateGA"
        output = render_maintenance(
            snapshot,
            {"task": ["consistency_history"], "page": ["2"]},
            "en",
        )
        assert (
            '<div class="consistency-findings consistency-cards '
            'consistency-history-cards">' in output
        )
        assert '<span class="consistency-ordinal">11.</span>' in output
        assert '<span class="consistency-ordinal">13.</span>' in output
        assert '<span class="consistency-ordinal">1.</span>' not in output
        assert '<ol class="consistency-findings ' not in output
        assert '<ul class="consistency-findings ' not in output
        assert output.index(">Game 03<") < output.index(">Game 02<")
        assert ">Game 13<" not in output

    @staticmethod
    def test_checks_pagination_keeps_total_and_reaches_every_article() -> None:
        """Navigate the complete list on the checks overview."""
        snapshot = consistency_snapshot()
        snapshot["consistency"]["items"] = [
            row
            for row in snapshot["consistency"]["items"]
            if row["kind"] == "homepage_history"
        ]
        for index, finding in enumerate(snapshot["consistency"]["items"]):
            finding["event_date"] = f"2026-10-{index + 1:02}"
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_consistency_checks(snapshot, None, None, locale)
            assert output.count('<article class="consistency-card"') == 10  # ruff: ignore[magic-value-comparison]
            total = Interface(locale).text(
                "consistency.article_count", count=13
            )
            assert (
                f'<p class="consistency-count" role="status">{total}</p>'
                in output
            )
            assert '<span class="consistency-ordinal">10.</span>' in output
            assert '<span class="consistency-ordinal">11.</span>' not in output
            assert output.index(">Game 13<") < output.index(">Game 04<")
            assert ">Game 03<" not in output
            assert (
                'href="/checks/?page=2&amp;lang='
                + locale
                + '#consistency_history"'
            ) in output
            assert (
                Interface(locale).text("consistency.view_all", count=13)
                not in output
            )
            assert 'rel="next"' in output
            assert 'rel="prev"' not in output
            later = render_consistency_checks(
                snapshot,
                None,
                None,
                locale,
                parameters={"page": ["2"]},
            )
            assert later.count('<article class="consistency-card"') == 3  # ruff: ignore[magic-value-comparison]
            assert (
                f'<p class="consistency-count" role="status">{total}</p>'
                in later
            )
            assert '<span class="consistency-ordinal">11.</span>' in later
            assert '<span class="consistency-ordinal">13.</span>' in later
            assert later.index(">Game 03<") < later.index(">Game 01<")
            assert ">Game 04<" not in later
            assert 'rel="prev"' in later
            assert 'rel="next"' not in later
            assert (
                'href="/checks/?page=1&amp;lang='
                + locale
                + '#consistency_history"'
            ) in later
            assert (
                Interface(locale).text(
                    "backlog.range",
                    start=11,
                    end=13,
                    count="13",
                )
                in later
            )
            filtered = render_maintenance(
                snapshot,
                {"task": ["consistency_history"], "q": ["Game 03"]},
                locale,
            )
            assert ">Game 03<" in filtered
            assert 'action="/checks/"' in filtered
            assert 'href="/checks/" class="back"' in filtered

    @staticmethod
    def test_checks_pages_preserve_other_groups_and_clamp_to_last_page() -> (
        None
    ):
        """Page homepage history and safely clamp huge page numbers."""
        snapshot = consistency_snapshot()
        output = render_consistency_checks(
            snapshot,
            None,
            None,
            "en",
            parameters={"page": ["9" * 1000]},
        )
        assert output.count('class="consistency-group"') == 6  # ruff: ignore[magic-value-comparison]
        assert output.count('<ul class="consistency-findings ') == 5  # ruff: ignore[magic-value-comparison]
        assert '<span class="consistency-ordinal">11.</span>' in output
        assert '<span class="consistency-ordinal">13.</span>' in output
        assert 'rel="next"' not in output

    def test_checks_reject_malformed_or_duplicate_page_controls(self) -> None:
        """Reject unsupported controls before selecting articles."""
        for parameters in (
            {"page": ["0"]},
            {"page": ["-1"]},
            {"page": ["01"]},
            {"page": ["bad"]},
            {"page": ["1", "2"]},
            {"page": []},
            {"size": ["9"]},
            {"size": ["10", "20"]},
            {"issue": ["unknown"]},
            {"issue": ["dyk", "dyk"]},
            {"q": ["Game", "Another"]},
        ):
            with (
                self.subTest(parameters=parameters),
                self.assertRaises(  # ruff: ignore[pytest-unittest-raises-assertion]
                    ValueError,
                ),
            ):
                render_consistency_checks(
                    consistency_snapshot(),
                    None,
                    None,
                    "en",
                    parameters=parameters,
                )

    @staticmethod
    def test_checks_filter_combined_article_cards_before_paging() -> None:
        """Keep evidence and native links for selected issue cards."""
        snapshot = consistency_snapshot()
        items = snapshot["consistency"]["items"]
        good = next(row for row in items if row["id"] == "homepage_history:1")
        items.extend([
            {
                **good,
                "id": "dyk-parameter",
                "expected_field": "dyk2entry",
            },
            {
                **good,
                "id": "banner-name",
                "kind": "banner_parameters",
                "page_id": 42,
                "title": "Banner only",
                "event_date": None,
                "expected_template": "WikiProject Video games",
                "expected_field": "name",
                "repair_id": None,
            },
        ])
        output = render_consistency_checks(
            snapshot,
            None,
            None,
            "zh-hant",
            parameters={"issue": ["", "dyk", "banner"], "size": ["20"]},
        )
        history = output.split("data-consistency-history", 1)[1].split(
            '<section class="consistency-group"', 1
        )[0]
        assert (
            '<p class="consistency-count" role="status">'
            "顯示 14 篇條目中的 2 篇</p>" in history
        )
        assert ">Game 01<" in history
        assert ">Banner only<" in history
        assert ">Game 02<" not in history
        assert "<code>dyk2entry</code>" in history
        assert "<code>maindateGA</code>" in history
        assert 'value="dyk" checked' in history
        assert 'value="good" checked' not in history
        assert 'action="/checks/#consistency_history"' in history
        assert '<input type="hidden" name="issue" value="banner">' in history
        assert '<option value="20" selected>' in history
        assert 'class="ui-table-pager__center" role="status"' in history
        assert 'name="page" min="1" max="1"' in history
        page = render_consistency_checks(
            snapshot,
            None,
            None,
            "en",
            parameters={"issue": ["good", "banner"]},
        )
        assert (
            'href="/checks/?page=2&amp;lang=en&amp;issue=good&amp;issue=banner'
            '#consistency_history"'
        ) in page
        empty = render_consistency_checks(
            snapshot,
            None,
            None,
            "en",
            parameters={"issue": [""]},
        )
        assert "No articles match these filters." in empty
        searched = render_consistency_checks(
            snapshot,
            None,
            None,
            "en",
            parameters={"issue": ["dyk", "banner"], "q": ["game 01"]},
        )
        assert "Showing 1 of 14 articles" in searched
        assert ">Game 01<" in searched
        assert ">Banner only<" not in searched
        assert (
            '&amp;issue=dyk&amp;issue=banner#consistency_history">Clear search'
            in searched
        )

    @staticmethod
    def test_talk_link_sits_once_beside_the_numbered_article_title() -> None:
        """Keep the talk destination beside the title in each locale."""
        snapshot = consistency_snapshot()
        finding = next(
            row
            for row in snapshot["consistency"]["items"]
            if row["kind"] == "homepage_history"
        )
        snapshot["consistency"]["items"] = [finding]
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_consistency_checks(snapshot, None, None, locale)
            heading = output.split(
                '<header class="consistency-finding-heading">', 1
            )[1].split(
                "</header>",
                1,
            )[0]
            talk = f'href="{finding["talk_url"]}"'
            assert '<span class="consistency-ordinal">1.</span>' in heading
            assert ">Game 01<" in heading
            assert '<span class="consistency-talk">' in heading
            assert talk in heading
            assert output.count(talk) == 1
            assert Interface(locale).text("consistency.talk") in heading

    @staticmethod
    def test_compact_cards_keep_history_separate_from_needed_updates() -> None:
        """Show every date while suggesting only the missing field."""
        snapshot = consistency_snapshot()
        finding = deepcopy(
            next(
                row
                for row in snapshot["consistency"]["items"]
                if row["kind"] == "homepage_history"
            ),
        )
        finding.update(
            expected_field="maindateGA",
            event_date="2026-10-30",
            suggested_parameters={"maindateGA": "2026-10-30"},
            article_history_present=True,
            appearance_history=[
                {
                    "field": field,
                    "date": day,
                    "source_title": "Homepage history",
                    "source_url": f"https://zh.wikipedia.org/wiki/History/{day}",
                    "source_revision": 101,
                    "source_timestamp": "2026-11-02T12:00:00Z",
                    "observed_at": "2026-11-03T00:05:00Z",
                }
                for field, day in (
                    ("maindateFA", "2020-02-03"),
                    ("maindateGA", "2019-02-04"),
                    ("maindateGA", "2026-10-30"),
                )
            ],
        )
        snapshot["consistency"]["items"] = [finding]
        output = render_consistency_checks(snapshot, None, None, "zh-hans")
        assert output.count('<article class="consistency-card"') == 1
        assert "讨论页有已确认的首页展示尚未记录。" in output
        assert " | maindateGA = 2026-10-30" in output
        assert " | maindateFA" not in output
        assert "{{Article history" not in output
        title = '<span class="cdx-accordion__header__title">'
        assert f"{title}首页展示记录</span>" in output
        assert f"{title}检查所用的页面与版本</span>" not in output
        rows = output.split('<ol class="consistency-appearance-list">', 1)[1]
        rows = rows.split("</ol>", 1)[0].split("<li>")[1:]
        for row, day in zip(
            rows,
            ("2026-10-30", "2026-10-30", "2020-02-03", "2019-02-04"),
            strict=True,
        ):
            assert f'<time datetime="{day}">' in row
            assert "<code>maindate" in row
            assert 'class="consistency-appearance-source"' in row
        assert "/History/2019-02-04" in rows[-1]
        assert "将这些参数加入现有的" not in output


class TestConsistencyAppearanceEvidence(TestCase):
    """Verify history evidence and manual parameter suggestions."""

    @staticmethod
    def test_repeated_appearance_evidence_keeps_latest_exact_proof() -> None:
        """Collapse repeats while retaining distinct source pages."""
        snapshot = consistency_snapshot()
        finding = next(
            row
            for row in snapshot["consistency"]["items"]
            if row["kind"] == "homepage_history"
        )
        day = "2026-07-25"
        source = "Wikipedia:Good article archive/2026"
        finding.update(event_date=day, source_title=source)
        repeated = {
            "field": "maindateGA",
            "date": day,
            "source_title": source.replace(" ", "_"),
            "observed_at": "2026-11-03T00:05:00Z",
        }
        finding["appearance_history"] = [
            {
                **repeated,
                "source_url": f"https://zh.wikipedia.org/w/index.php?oldid={revision}",
                "source_revision": revision,
            }
            for revision in range(174, 100, -1)
        ] + [
            {
                **repeated,
                "source_url": "https://zh.wikipedia.org/wiki/Wikipedia:Good_article_archive/2026",
                "observed_at": "2026-11-04T00:05:00Z",
            },
            {
                **repeated,
                "source_title": "Wikipedia:Today's good article/2026-07-25",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=301",
                "source_revision": 301,
            },
        ]
        snapshot["consistency"]["items"] = [finding]
        retained = deepcopy(finding)
        output = render_consistency_checks(snapshot, None, None, "en")
        title = '<span class="cdx-accordion__header__title">'
        assert f"{title}Homepage appearances</span>" in output
        assert f"{title}Sources used in this check</span>" not in output
        assert 'oldid=201"' not in output
        assert 'oldid=174"' in output
        assert 'oldid=173"' not in output
        assert 'oldid=301"' in output
        assert output.count(f" | maindateGA = {day}") == 1
        assert finding == retained

    @staticmethod
    def test_ambiguous_history_keeps_evidence_without_fallback_code() -> None:
        """Withhold fallback for ambiguous current templates."""
        snapshot = consistency_snapshot()
        finding = deepcopy(
            next(
                row
                for row in snapshot["consistency"]["items"]
                if row["kind"] == "homepage_history"
            ),
        )
        finding.update(
            suggested_parameters={},
            suggested_parameters_available=False,
            removable_dyk_template_count=2,
        )
        snapshot["consistency"]["items"] = [finding]
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_consistency_checks(snapshot, None, None, locale)
            assert (
                Interface(locale).text("consistency.ambiguous_history")
                in output
            )
            assert '<article class="consistency-card"' in output
            assert (
                'href="https://zh.wikipedia.org/w/index.php?oldid=101"'
                in output
            )
            assert 'class="consistency-code"' not in output
            assert " | maindateGA" not in output
            assert 'data-copy-target="history-code-' not in output

    @staticmethod
    def test_numbered_parameters_and_safe_dyk_conversion_are_literal() -> None:
        """Offer verified slots and lossless legacy conversion."""
        snapshot = consistency_snapshot()
        finding = deepcopy(
            next(
                row
                for row in snapshot["consistency"]["items"]
                if row["kind"] == "homepage_history"
            ),
        )
        finding.update(
            suggested_parameters={
                "dyk2entry": "A verified hook about [[Game]]?",
                "itn2date": "2026-10-29",
                "otd2oldid": "12345",
                "otd2date": "2026-10-31",
                "dyk1date": "2019-02-04",
                "dyk2date": "2026-10-30",
            },
            article_history_present=False,
            legacy_dyk_template_count=2,
            removable_dyk_template_count=2,
        )
        snapshot["consistency"]["items"] = [finding]
        output = render_consistency_checks(snapshot, None, None, "zh-hans")
        assert "{{Article history\n | itn2date  = 2026-10-29" in output
        assert (
            " | dyk1date  = 2019-02-04\n\n | dyk2date  = 2026-10-30" in output
        )
        assert " | dyk2entry = A verified hook about [[Game]]?" in output
        assert " | otd2date  = 2026-10-31\n | otd2oldid = 12345\n}}" in output
        removal = Interface("zh-hans").text("consistency.remove_dyk", count=2)
        assert removal in output
        assert 'method="post"' not in output
        finding["removable_dyk_template_count"] = 0
        output = render_consistency_checks(snapshot, None, None, "zh-hans")
        assert removal not in output

    @staticmethod
    def test_history_code_aligns_keys_and_separates_each_notice_slot() -> None:
        """Keep FA/GA adjacent, multiline hooks and separate notices."""
        finding = deepcopy(
            next(
                row
                for row in consistency_snapshot()["consistency"]["items"]
                if row["kind"] == "homepage_history"
            ),
        )
        hook = "Which [[Game]] used {{lang|en|A & B}}?\nSecond source line."
        finding.update(
            article_history_present=False,
            suggested_parameters={
                "maindateFA": ("<!-- 2018-10-30, 2022-07-23 --> 2026-10-13"),
                "maindateGA": "2018-09-16",
                "itn1date": "2020-01-01",
                "itn1link": "Wikipedia:First news",
                "itn2date": "2021-01-01",
                "dyk1date": "2020-02-01",
                "dyk1entry": hook,
                "dyk2date": "2021-02-01",
                "dyk2entry": "Second hook",
                "otd1date": "2020-03-01",
                "otd1oldid": "123",
                "otd2date": "2021-03-01",
                "otd2oldid": "456",
            },
        )
        code = finding_details({"consistency": [finding]}, Interface("en"))[0][
            "code"
        ]
        assert code == (
            "{{Article history\n"
            " | maindateFA = "
            "<!-- 2018-10-30, 2022-07-23, --> 2026-10-13\n"
            " | maindateGA = 2018-09-16\n\n"
            " | itn1date   = 2020-01-01\n"
            " | itn1link   = Wikipedia:First news\n\n"
            " | itn2date   = 2021-01-01\n\n"
            " | dyk1date   = 2020-02-01\n"
            f" | dyk1entry  = {hook}\n\n"
            " | dyk2date   = 2021-02-01\n"
            " | dyk2entry  = Second hook\n\n"
            " | otd1date   = 2020-03-01\n"
            " | otd1oldid  = 123\n\n"
            " | otd2date   = 2021-03-01\n"
            " | otd2oldid  = 456\n"
            "}}"
        )
        snapshot = consistency_snapshot()
        snapshot["consistency"]["items"] = [finding]
        output = render_consistency_checks(snapshot, None, None, "en")
        assert code in unescape(output)
        assert "&lt;!-- 2018-10-30, 2022-07-23, --&gt;" in output
        assert "maindateFA2" not in output
        finding["article_history_present"] = True
        partial = finding_details(
            {"consistency": [finding]},
            Interface("en"),
        )[0]["code"]
        assert partial == code.removeprefix(
            "{{Article history\n",
        ).removesuffix(
            "\n}}",
        )

    @staticmethod
    def test_numbered_migration_names_the_old_parameters_to_remove() -> None:
        """Keep replacement code beside its precise cleanup hint."""
        snapshot = consistency_snapshot()
        finding = deepcopy(
            next(
                row
                for row in snapshot["consistency"]["items"]
                if row["kind"] == "homepage_history"
            ),
        )
        finding.update(
            expected_field="dyk1entry",
            article_history_present=True,
            suggested_parameters={
                "dyk1date": "2026-10-30",
                "dyk1entry": "Which [[Game]]?",
            },
            obsolete_parameters=["dykdate", "dykentry"],
        )
        snapshot["consistency"]["items"] = [finding]
        output = render_consistency_checks(snapshot, None, None, "zh-hans")
        label = Interface("zh-hans").text("consistency.remove_parameters")
        assert label + "<code>dykdate</code>、<code>dykentry</code>" in output
        assert " | dyk1date  = 2026-10-30" in output
        assert " | dyk1entry = Which [[Game]]?" in output

    @staticmethod
    def test_unknown_dyk_hook_is_omitted_from_copyable_code() -> None:
        """Preserve an existing hook when only its date is known."""
        finding = deepcopy(
            next(
                row
                for row in consistency_snapshot()["consistency"]["items"]
                if row["kind"] == "homepage_history"
            ),
        )
        finding.update(
            expected_field="dyk1date",
            article_history_present=True,
            suggested_parameters={"dyk1date": "2026-10-30"},
        )
        detail = finding_details({"consistency": [finding]}, Interface("en"))[
            0
        ]
        assert detail["code"] == " | dyk1date = 2026-10-30"
        assert detail["missing_fields"] == ["dyk1date"]
        assert finding["suggested_parameters"] == {
            "dyk1date": "2026-10-30",
        }
