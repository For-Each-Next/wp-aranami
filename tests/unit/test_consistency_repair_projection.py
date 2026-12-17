"""Verify manual header projection and runtime snapshot integration."""

# The fixtures use small protocol scalar values.

from __future__ import annotations

import copy
import datetime as dt
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import mwparserfromhell
from wiki_fixtures import OfflineSite

from data.consistency import repair_identity, valid_repair_input
from runtime.fetch import consistency_repairs as coordinator
from tasks.zhwiki.homepage_parameters import (
    HomepageAppearance,
    prepare_banner_parameter_repair,
    prepare_history_suggestions,
    prepare_section0_repair,
)
from updater.edit_summary import MAX_EDIT_SUMMARY_BYTES
from updater.services.zhwiki.consistency_repairs import (
    render_section0_repair,
    section0_edit_summary,
)

_SITE = OfflineSite("zh", "wikipedia")
_ALIASES = ("Template:Article history", "Template:ArticleHistory")
_DYK = ("Template:DYKtalk",)
_ITN = ("Template:ITNtalk",)
_SUMMARY_ATTRIBUTION = " [[toolforge:aranami|🌀]]"
_BANNER_ALIASES = {
    "WikiProject Video games": ("Template:電子遊戲專題",),
    "WikiProject banner shell": ("Template:WPBS",),
}


def _record(
    text: str,
    appearances: tuple[HomepageAppearance, ...] = (),
    *,
    banner_aliases: dict[str, tuple[str, ...]] | None = None,
    archive_title: str | None = None,
) -> dict:
    """Prepare source facts from a real leading-section fixture.

    Returns:
        One exact checked header and its supported literal repair plan.
    """
    suggestions = prepare_history_suggestions(
        text,
        [HomepageAppearance("maindateGA", dt.date(2020, 8, 7)), *appearances],
        aliases=_ALIASES,
        legacy_dyk_aliases=_DYK,
        legacy_itn_aliases=_ITN,
        article_title=archive_title,
        dyk_archive_aliases=("Template:DYKEntry/archive",),
        site=_SITE,
    )
    facts = prepare_section0_repair(
        text,
        suggestions,
        aliases=_ALIASES,
        legacy_dyk_aliases=_DYK,
        legacy_itn_aliases=_ITN,
        site=_SITE,
        banner_aliases=banner_aliases,
    )
    assert facts is not None
    value = {
        "page_id": 1,
        "talk_page_id": 2,
        "title": "Talk:Game",
        "revision_id": 42,
        "timestamp": "2026-11-13T12:00:00+00:00",
        **facts,
    }
    return {"id": repair_identity(value), **value}


class HomepageDateProjectionTests(TestCase):
    """Reproject saved date plans in the current comment format."""

    @staticmethod
    def test_existing_plan_can_be_reprojected_with_trailing_comma() -> None:
        """Keep earlier dates commented and the latest date active."""
        original = "{{Article history|maindateGA=2015-04-08}}\n"
        repair = _record(original)
        for legacy in (
            "<!-- 2015-04-08 --> 2020-08-07",
            "2015-04-08, 2020-08-07",
        ):
            repair["parameters"]["maindateGA"] = legacy
            repair["id"] = repair_identity(repair)
            result = render_section0_repair(repair)
            assert "| maindateGA = <!-- 2015-04-08, --> 2020-08-07" in result
            assert repair["original_text"] == original


class BannerNameProjectionTests(TestCase):
    """Verify literal banner name repairs and their source scope."""

    @staticmethod
    def test_lone_banner_rename_preserves_arguments_and_other_text() -> None:
        """Rename only the active template name in its banner shell."""
        source = (
            "{{WPBS|1=\n"
            "{{ Template:wikiProject_Electronic_games "
            "|class=GA|keep={{x|y}}}}\n"
            "{{WikiProject Other|class=GA}}\n}}\n"
            "<!-- {{WikiProject Electronic games}} -->\n"
            "==Discussion==\n{{WikiProject Electronic games|class=B}}\n"
        )
        banner = prepare_banner_parameter_repair(
            source,
            site=_SITE,
            aliases=_BANNER_ALIASES,
        )
        assert banner is not None
        value = {
            "page_id": 1,
            "talk_page_id": 2,
            "title": "Talk:Game",
            "revision_id": 42,
            "timestamp": "2026-11-13T12:00:00+00:00",
            **banner,
        }
        record = {"id": repair_identity(value), **value}
        assert render_section0_repair(record) == banner[
            "original_text"
        ].replace(
            "wikiProject_Electronic_games",
            "WikiProject Video games",
            1,
        )
        assert section0_edit_summary(record) == (
            "Rename {{WikiProject Electronic games}} "
            "to {{WikiProject Video games}}." + _SUMMARY_ATTRIBUTION
        )

    @staticmethod
    def test_rename_skips_duplicate_active_project_banners() -> None:
        """Withhold the rename when another active banner exists."""
        source = (
            "{{WikiProject Electronic games|class=GA}}\n"
            "{{電子遊戲專題|class=B}}\n"
        )
        assert (
            prepare_banner_parameter_repair(
                source,
                site=_SITE,
                aliases=_BANNER_ALIASES,
            )
            is None
        )


class TestITNProjection(TestCase):
    """Retire only fully represented standalone lead notices."""

    @staticmethod
    def test_removes_only_itn_notices_preserved_in_history() -> None:
        """Retain a notice when its date or oldid is still missing."""
        preserved = "{{ITNtalk|2026年|11月24日|oldid1=95787947}}"
        unmatched = (
            "{{ITNtalk|date=2026-11-21|oldid=1234}}\n"
            "{{ITNtalk|date=2026-11-24|oldid=5678}}\n"
            "{{ITNtalk|date=2026-11-24|alt=yes}}\n"
            "{{ITNtalk|date=2026-11-24|oldid1=95787947|oldid2=95787947}}\n"
            "{{ITNtalk|2026年|11月21日|date1=2026-11-24}}\n"
            "{{ITNtalk|date=2026-11-21|date=2026-11-24}}\n"
        )
        text = (
            f"{preserved}\n{unmatched}"
            "{{Article history|maindateGA=2020-08-07|itn1date=2026-11-24"
            "|itn1link=Special:PermanentLink/95787947}}\n"
        )
        record = _record(text)
        assert record["parameters"] == {}
        assert valid_repair_input(record)
        proposal = render_section0_repair(record)
        assert preserved not in proposal
        assert unmatched in proposal
        assert "Special:PermanentLink/95787947" in proposal
        assert "Move {{ITNtalk}} entries" in section0_edit_summary(record)


class TestSection0Projection(TestCase):
    """Apply prepared changes to complete checked leads."""

    @staticmethod
    def test_cleanup_preserves_active_keys_and_literal_examples() -> None:
        """Clean unused keys in verified active project banners."""
        before = (
            "<!-- {{電子遊戲專題|b1=yes}} -->\n"
            "{{WPBS|class=C|1=\n"
            "{{電子遊戲專題|importance=Low | b1 = {{example|a=b}}"
            "|b1=yes|b6=yes|attention=yes|unused=retired|unexpected"
            "| Genshin = {{yes}} |needs-infobox=yes|cover=yes}}\n"
            "{{ACG專題|b1=yes|attention=yes}}\n}}\n"
        )
        discussion = "== Notes ==\n{{電子遊戲專題|b1=yes}}"
        facts = prepare_banner_parameter_repair(
            before + discussion,
            site=_SITE,
            aliases=_BANNER_ALIASES,
        )
        assert facts is not None
        value = {
            **facts,
            "page_id": 1,
            "talk_page_id": 2,
            "title": "Talk:Game",
            "revision_id": 42,
            "timestamp": "2026-11-13T12:00:00+00:00",
        }
        value["id"] = repair_identity(value)
        assert render_section0_repair(value) == (
            "<!-- {{電子遊戲專題|b1=yes}} -->\n"
            "{{WPBS|class=C|1=\n"
            "{{電子遊戲專題|importance=Low "
            "| MiHoYo = {{yes}} |needs-infobox=yes|cover=yes}}\n"
            "{{ACG專題|b1=yes|attention=yes}}\n}}\n"
        )
        assert section0_edit_summary(value) == (
            "Clean up {{WikiProject Video games}} parameters."
            + _SUMMARY_ATTRIBUTION
        )

    @staticmethod
    def test_banner_cleanup_and_history_share_one_proposed_lead() -> None:
        """Apply both repairs when a project banner changes slots."""
        original = (
            "{{WikiProject Video games|class=C|b6=yes|attention=yes"
            "|Genshin=yes|MiHoYo=|screenshot=yes}}\n"
            "{{Article history|action1=GAN|action1result=listed}}\n"
        )
        record = _record(original, banner_aliases=_BANNER_ALIASES)
        banner = prepare_banner_parameter_repair(
            original,
            site=_SITE,
            aliases=_BANNER_ALIASES,
        )
        assert banner is not None
        record["banner_parameter_edits"] = banner["banner_parameter_edits"]
        record["id"] = repair_identity(record)

        proposal = render_section0_repair(record)

        assert "| maindateGA" in proposal
        assert proposal.endswith(
            "{{WikiProject Video games|class=C|MiHoYo=|screenshot=yes}}\n",
        )
        assert "b6=" not in proposal
        assert "attention=" not in proposal
        assert "Genshin=" not in proposal
        assert section0_edit_summary(record) == (
            "Update recorded homepage appearances in {{Article history}}. "
            "Clean up {{WikiProject Video games}} parameters. "
            "Reorder the banners per [[WP:TALKORDER]]." + _SUMMARY_ATTRIBUTION
        )

    @staticmethod
    def test_requested_hook_uses_aligned_block_style() -> None:
        """Keep the complete hook in the requested canonical block."""
        hook = (
            "'''[[仓田真白|哪個《BanG Dream!》角色]]'''為作中"
            "-{zh-cn:乐队;zh-hk:樂隊;zh-tw:樂團;}-Morfonica的主唱\uff1f"
        )
        source = (
            "{{Article history\n|dyk1date=2026-10-05|dyk1entry=" + hook + "}}"
        )
        record = _record(source)
        record["parameters"] = {
            "dyk1date": "2026-10-05",
            "dyk1entry": hook,
        }
        record["id"] = repair_identity(record)
        assert render_section0_repair(record) == (
            "{{Article history\n"
            "| dyk1date  = 2026-10-05\n"
            "| dyk1entry = " + hook + "\n}}"
        )

    @staticmethod
    def test_formatting_preserves_complex_parameter_values() -> None:
        """Reformat boundaries while retaining all parameter content."""
        value = (
            "first <!-- preserve this comment -->\n"
            "* {{nowrap|[[Game|name]]}}\n\nlast"
        )
        source = "{{Article history|currentstatus=GA|notes=" + value + "}}\n"
        result = render_section0_repair(_record(source))
        template = mwparserfromhell.parse(result).filter_templates()[0]
        assert str(template.get("notes").value).strip() == value
        assert str(template.get("currentstatus").value).strip() == "GA"
        assert "\n| currentstatus = GA\n" in result
        assert "\n| maindateGA    = 2020-08-07\n}}\n" in result

    @staticmethod
    def test_legacy_conversion_removes_only_adjacent_blank_lines() -> None:
        """Keep one newline around history and preserve other gaps."""
        before = "\n\n{{Talk header}}"
        after = (
            "{{WikiProject Video games|class=GA}}\n\n"
            "<!-- unrelated spacing -->\n\n{{Archives}}\n"
        )
        source = (
            before
            + "\n\n\n  {{DYKtalk|date=2020-08-13|entry=Which [[Game]]?}}\n"
            + "\n\n"
            + after
        )
        result = render_section0_repair(_record(source))
        assert result.startswith(before + "\n{{Article history\n")
        assert "\n}}\n" + after in result
        assert result.endswith(after)
        assert "DYKtalk" not in result

    @staticmethod
    def test_indented_removed_line_does_not_corrupt_insertion_boundary() -> (
        None
    ):
        """Map an insertion within a removed line's indentation."""
        source = (
            " \n  {{DYKtalk|date=2020-08-13|entry=Which [[Game]]?}}\n\n"
            "{{WikiProject Video games|class=GA}}\n"
        )
        result = render_section0_repair(_record(source))
        assert result.startswith("{{Article history\n")
        assert result.endswith("\n}}\n{{WikiProject Video games|class=GA}}\n")
        assert "\n\n" not in result

    @staticmethod
    def test_significant_positional_whitespace_is_not_silently_changed() -> (
        None
    ):
        """Reject implicit values with significant whitespace."""
        record = _record("{{Article history| keep spaces |currentstatus=GA}}")
        rejected = False
        try:
            render_section0_repair(record)
        except ValueError:
            rejected = True
        assert rejected

    @staticmethod
    def test_exact_spans_preserve_quotes_unrelated_fields_and_tail() -> None:
        """Update the active target and preserve quoted examples."""
        history = "{{Article history|action1=GAN|action1result=listed}}"
        before = "<!-- " + history + " -->\n{{Maintained|Editor}}\n"
        after = "\n{{WikiProject Video games|class=GA}}\n<!-- keep -->\n"
        tail = "== Discussion ==\nThe rest of this page stays here.\n"
        record = _record(before + history + after + tail)
        original = copy.deepcopy(record)
        result = render_section0_repair(record)
        assert record == original
        assert result.startswith("<!-- " + history + " -->\n")
        assert "{{Maintained|Editor}}\n" in result
        assert result.endswith(after)
        assert tail not in result
        assert (
            record["original_text"] + tail == before + history + after + tail
        )
        active = next(
            template
            for template in mwparserfromhell.parse(result).filter_templates()
            if str(template.name).strip() == "Article history"
        )
        assert str(active.get("action1").value).strip() == "GAN"
        assert str(active.get("action1result").value).strip() == "listed"
        assert str(active.get("maindateGA").value).strip() == "2020-08-07"

    @staticmethod
    def test_new_history_preserves_header_and_nested_hook_markup() -> None:
        """Convert a proven notice into a complete new history."""
        banner = (
            "{{WikiProject Video games|class=GA}}\n{{Translated|en|Game}}\n"
        )
        hook = "Which '''[[Game|title]]''' uses {{nowrap|A|B}}?"
        legacy = "{{DYKtalk|date=2020-08-13|entry=" + hook + "}}"
        record = _record(
            legacy + "\n" + banner + "== Talk ==\nKeep discussion",
        )
        result = render_section0_repair(record)
        assert legacy not in result
        assert result.endswith("\n" + banner)
        template = mwparserfromhell.parse(result).filter_templates()[0]
        assert str(template.name).strip() == "Article history"
        assert str(template.get("dyk1entry").value).strip() == hook
        assert str(template.get("dyk1date").value).strip() == "2020-08-13"
        assert str(template.get("maindateGA").value).strip() == "2020-08-07"

    @staticmethod
    def test_dyk_archive_keeps_votes_below_the_reordered_banners() -> None:
        """Move the trailing contest banner without moving the votes."""
        category = "{{Unregistered CGroup|Dota 2}}"
        project = (
            "{{WikiProject banner shell|class=B|1=\n"
            "{{WikiProject Video games}}\n}}"
        )
        contest = "{{DC24/talk|topic=體|type=达}}"
        archive = (
            "{{DYKEntry/archive|article=Game|question=Which [[Game]]?}}\n"
            "** {{支持}}--[[User:A]] 2026年8月15日 (六) 06:53 (UTC)\n"
            "{{DYKvoteF}}\n"
        )
        source = (
            "{{DYKtalk|date=2026-08-26}}\n"
            f"{category}\n{project}\n\n\n{archive}{contest}\n"
        )
        result = render_section0_repair(_record(source, archive_title="Game"))
        assert result.startswith("{{Article history\n")
        assert "| dyk1entry" in result
        assert "Which [[Game]]?" in result
        assert f"\n{contest}\n{project}\n{category}\n\n\n{archive}" in result
        assert result.count(contest) == 1
        assert result.rstrip().endswith(archive.rstrip())

    @staticmethod
    def test_new_history_follows_redirected_mixed_script_notices() -> None:
        """Put history after notices and ahead of the project shell."""
        before = (
            "<!-- {{WikiProject banner shell}} is only an example -->\n"
            "{{GAN}}\n{{跳至讨论}}\n{{討論顶板}}\n{{Warning}}\n"
        )
        after = "{{多个專題|1={{WPVG|class=GA}}}}\n{{译自|en|Game}}\n"
        aliases = {
            "GA nominee": ("Template:GA nominee", "Template:GAN"),
            "跳至討論": ("Template:跳至讨论",),
            "Talk header": ("Template:討論頂板",),
            "WikiProject banner shell": ("Template:多個專題",),
            "Translated page": ("Template:译自",),
        }
        record = _record(before + after, banner_aliases=aliases)
        result = render_section0_repair(record)
        assert result.index("{{Warning}}") < result.index("{{Article history")
        assert result.index("{{Article history") < result.index("{{多个專題")
        assert result.endswith(after)
        assert before.rstrip() in result

    @staticmethod
    def test_existing_history_moves_after_header_before_project_banners() -> (
        None
    ):
        """Relocate history and preserve unrelated source spans."""
        header = "{{Talk header}}\n"
        projects = "{{WikiProject Video games|class=GA}}\n{{Archives}}\n"
        history = "{{Article history|action1=GAN|action1result=listed}}"
        for source in (
            history + "\n" + header + projects,
            header + projects + history + "\n",
        ):
            result = render_section0_repair(_record(source))
            assert result.index("{{Talk header}}") < result.index(
                "{{Article history",
            )
            assert result.index("{{Article history") < result.index(
                "{{WikiProject Video games",
            )
            assert header.rstrip() in result
            assert projects in result
            assert result.count("{{Article history") == 1
            template = mwparserfromhell.parse(result).filter_templates()[1]
            assert str(template.get("action1result").value).strip() == "listed"

    @staticmethod
    def test_history_precedes_unfamiliar_project_banners() -> None:
        """Put history before known and unfamiliar project banners."""
        source = (
            "{{Talk header}}\n{{WikiProject Taiwan|class=GA}}\n"
            "{{Article history}}\n{{WikiProject Video games|class=GA}}\n"
        )
        result = render_section0_repair(_record(source))
        assert result.index("{{Talk header}}") < result.index(
            "{{Article history",
        )
        assert result.index("{{Article history") < result.index(
            "{{WikiProject Taiwan",
        )
        assert "{{WikiProject Taiwan|class=GA}}\n" in result
        assert "{{WikiProject Video games|class=GA}}\n" in result

    @staticmethod
    def test_chinese_guideline_orders_banners_and_categories() -> None:
        """Apply the local ordered groups and Biography precedence."""
        expected = [
            "{{GA nominee|status=keep}}",
            "{{跳至討論}}",
            "{{討論頁重定向|Talk:Other}}",
            "{{Talk header}}",
            "{{Notice|text=keep}}",
            "{{Warning|1=keep}}",
            "{{FAQ|1=keep}}",
            "{{Old moves|1=keep}}",
            "{{Article history}}",
            "{{WikiProject Biography|living=yes}}",
            "{{WikiProject Taiwan|class=GA}}",
            "{{WikiProject Video games|class=GA}}",
            "{{Image requested}}",
            "{{Connected contributor|User=Example}}",
            "{{To do|1=keep}}",
            "{{Reliable sources for medical articles}}",
            "{{Translated page|en|Game}}",
            "{{Section sizes}}",
            "{{Archives}}",
            "[[Category:Example|Sort key]]",
        ]
        reversed_groups = list(reversed(expected))
        first = reversed_groups.index("{{WikiProject Video games|class=GA}}")
        second = reversed_groups.index("{{WikiProject Taiwan|class=GA}}")
        reversed_groups[first], reversed_groups[second] = (
            reversed_groups[second],
            reversed_groups[first],
        )
        source = "\n".join(reversed_groups) + "\n"
        result = render_section0_repair(_record(source))
        positions = [
            result.index(
                value
                if value != "{{Article history}}"
                else "{{Article history\n",
            )
            for value in expected
        ]
        assert positions == sorted(positions)
        assert result.count("{{Article history") == 1

    @staticmethod
    def test_unknown_source_slots_and_equal_rank_banners_are_preserved() -> (
        None
    ):
        """Keep unknown nodes fixed while known template calls move."""
        untouched = "\n<!-- Keep this comment -->\n{{Mystery|x={{nested}}}}\n"
        source = (
            "{{Archives}}"
            + untouched
            + "{{WikiProject Video games}}\n"
            + "{{Talk header}}\n"
            + "{{Notice|1=First}}\n{{Notice|1=Second}}\n"
            + "{{Article history|notes=Keep <!-- note -->}}\n"
        )
        result = render_section0_repair(_record(source))
        assert result.startswith("{{Talk header}}" + untouched)
        assert result.index("{{Notice|1=First}}") < result.index(
            "{{Notice|1=Second}}",
        )
        assert result.index("{{Article history") < result.index(
            "{{WikiProject Video games}}",
        )
        assert result.endswith("{{Archives}}\n")
        assert "Keep <!-- note -->" in result

    @staticmethod
    def test_old_saved_plans_keep_their_original_projection_contract() -> None:
        """Project older saved inputs without collecting new sources."""
        record = _record("{{Talk header}}\n{{Article history}}\n")
        record.pop("banner_order")
        record.pop("history_order")
        record["history_insertion"] = len("{{Talk header}}")
        record["id"] = repair_identity(record)
        result = render_section0_repair(record)
        assert result.startswith("{{Talk header}}\n{{Article history\n")

    @staticmethod
    def test_quoted_and_nested_notices_cannot_move_history() -> None:
        """Keep quoted rules inert and preserve unknown wrappers."""
        source = (
            "{{Article history}}\n{{WikiProject Video games}}\n"
            "<nowiki>{{Talk header}}</nowiki>\n"
            "{{wrapper|example={{Warning}}}}\n"
        )
        result = render_section0_repair(_record(source))
        assert result.startswith("{{Article history")
        assert result.endswith(source[source.index("\n") :])

    @staticmethod
    def test_obsolete_fields_are_removed_only_after_numbered_migration() -> (
        None
    ):
        """Migrate complete notice fields before removing old keys."""
        record = _record(
            "{{Article history|dykdate=2020-08-13"
            "|action1=GAN|action1result=listed}}\n",
            (
                HomepageAppearance(
                    "dykdate",
                    dt.date(2020, 8, 13),
                    entry="Which [[Game]]?",
                ),
            ),
        )
        result = render_section0_repair(record)
        template = mwparserfromhell.parse(result).filter_templates()[0]
        assert not template.has("dykdate")
        assert not template.has("dykentry")
        assert (
            str(template.get("dyk1entry").value).strip() == "Which [[Game]]?"
        )
        assert str(template.get("action1").value).strip() == "GAN"

    @staticmethod
    def test_invalid_source_identity_is_not_projected() -> None:
        """Reject source changed after its proof was recorded."""
        record = _record("{{Article history}}\n")
        record["original_text"] += "different source"
        assert not valid_repair_input(record)
        rejected = False
        try:
            render_section0_repair(record)
        except ValueError:
            rejected = True
        assert rejected

    @staticmethod
    def test_dc_notices_follow_history_without_changing_parameters() -> None:
        """Keep contest content intact below Article history."""
        notices = (
            "{{DC24/talk|topic=撰|type=达|media=1|spoken=1|pic=1|video=1}}",
            "{{DC16/talk|topic=文|type=GA|improve=1|unknown=Keep}}",
        )
        source = (
            notices[0]
            + "\n{{WikiProject Video games}}\n"
            + notices[1]
            + "\n{{Article history}}\n{{Talk header}}\n"
        )
        record = _record(source)
        assert not any(key.startswith("DC") for key in record["parameters"])
        result = render_section0_repair(record)
        positions = [
            result.index(value)
            for value in (
                "{{Talk header}}",
                "{{Article history",
                *notices,
                "{{WikiProject Video games}}",
            )
        ]
        assert positions == sorted(positions)
        for notice in notices:
            assert result.count(notice) == 1
        assert "legacy_dc_templates" not in record


class TestHeaderPreservation(TestCase):
    """Keep unrelated source intact across current and saved plans."""

    @staticmethod
    def test_adjacent_banners_have_one_line_break() -> None:
        """Compact banner separators while keeping unrelated source."""
        contest = "{{DC24/talk|topic=大|type=达}}"
        shell = (
            "{{WikiProject banner shell|class=B|1=\n"
            "{{WikiProject Video games|importance=Low}}\n}}"
        )
        tail = (
            "\n\n<!-- Keep -->\n\n{{Translated page|en|Game}}\n\n  Lead text\n"
        )
        for separator, expected in (("\n \t\n", "\n"), ("\r\n\r\n", "\r\n")):
            original = (
                "{{Article history}}\n\n" + contest + separator + shell + tail
            )
            record = _record(original + "== Discussion ==\n\nReply\n")
            result = render_section0_repair(record)
            assert result.endswith(
                "\n}}\n" + contest + expected + shell + tail,
            )
            assert "TALKORDER" not in section0_edit_summary(record)

    @staticmethod
    def test_reordered_history_preserves_preformatted_prose() -> None:
        """Keep source indentation after moving the history slot."""
        for indentation in (" ", "\t", " \t"):
            prose = indentation + "preformatted source  \t"
            source = (
                "{{WikiProject Video games}}\n"
                + prose
                + "\n{{Article history}}\n"
            )
            result = render_section0_repair(_record(source))
            assert result.startswith("{{Article history\n")
            assert "\n}}\n" + prose + "\n" in result
            assert result.endswith("{{WikiProject Video games}}\n")

    @staticmethod
    def test_boundary_cleanup_keeps_nonblank_line_whitespace() -> None:
        """Keep content-line spaces in current and saved plans."""
        before = "prose before  \t"
        after = " \tpreformatted prose after  \t"
        for newline in ("\n", "\r\n", "\r"):
            source = (
                before
                + newline
                + " \t"
                + newline
                + "{{Article history}}"
                + newline
                + " \t"
                + newline
                + after
                + newline
            )
            for legacy in (False, True):
                record = _record(source)
                if legacy:
                    record.pop("banner_order")
                    record.pop("history_order")
                    record["history_insertion"] = record["history_template"][
                        "start"
                    ]
                    record["id"] = repair_identity(record)
                result = render_section0_repair(record)
                assert result.startswith(before + "\n{{Article history\n")
                assert "\n}}\n" + after + newline in result
                assert "\n}}\n\n" not in result

    @staticmethod
    def test_saved_history_preserves_indented_following_prose() -> None:
        """Keep indentation when projecting older cached plans."""
        source = "{{Article history}}\n\n \tpreformatted source\n"
        record = _record(source)
        record.pop("banner_order")
        record.pop("history_order")
        record["id"] = repair_identity(record)
        result = render_section0_repair(record)
        assert "\n}}\n \tpreformatted source\n" in result

    @staticmethod
    def test_verified_dc_aliases_keep_their_literal_call() -> None:
        """Keep a verified contest alias literal while ordering."""
        notice = "{{第十七次動員令/討論|topic=女|type=特|other=Unchanged}}"
        source = notice + "\n{{Article history}}\n"
        record = _record(
            source,
            banner_aliases={"DC17/talk": ("Template:第十七次動員令/討論",)},
        )
        result = render_section0_repair(record)
        assert result.index("{{Article history") < result.index(notice)
        assert result.endswith(notice + "\n")

    @staticmethod
    def test_conversion_summary_reports_hooks_and_actual_reordering() -> None:
        """Describe the conversion, added hooks and reordered slots."""
        legacy = "{{DYKtalk|date=2026-08-22|entry=Which [[Game]] is this?}}\n"
        contest = "{{DC24/talk|topic=大|type=达}}\n"
        project = "{{WikiProject Video games}}\n"
        appearance = HomepageAppearance(
            "dykdate",
            dt.date(2026, 8, 23),
            entry="Which other [[Game]] is this?",
        )
        record = _record(project + contest + legacy, (appearance,))
        summary = section0_edit_summary(record)
        conversion = (
            "Convert {{DYKtalk}} to {{Article history}} and add the "
            "Did you know hooks."
        )
        assert (
            summary
            == conversion
            + " Reorder the banners per [[WP:TALKORDER]]."
            + _SUMMARY_ATTRIBUTION
        )
        assert len(summary.encode()) <= MAX_EDIT_SUMMARY_BYTES
        record = _record(legacy + contest + project, (appearance,))
        assert (
            section0_edit_summary(record) == conversion + _SUMMARY_ATTRIBUTION
        )

    @staticmethod
    def test_summary_distinguishes_existing_and_new_history() -> None:
        """Describe the action on the actual destination template."""
        history = "{{Article history}}\n"
        legacy = "{{DYKtalk|date=2026-08-22|entry=Which [[Game]] is this?}}\n"
        assert section0_edit_summary(_record(history)) == (
            "Update recorded homepage appearances in {{Article history}}."
            + _SUMMARY_ATTRIBUTION
        )
        assert section0_edit_summary(_record(history + legacy)) == (
            "Move {{DYKtalk}} entries into {{Article history}} and add the "
            "Did you know hook." + _SUMMARY_ATTRIBUTION
        )
        record = _record("{{WikiProject Video games}}\n")
        assert section0_edit_summary(record) == (
            "Add {{Article history}} with recorded homepage appearances."
            + _SUMMARY_ATTRIBUTION
        )


class TestEmptyHistoryParameters(TestCase):
    """Check position and content when updating an Article history."""

    @staticmethod
    def test_empty_positional_slots_keep_later_keys_and_comments() -> None:
        """Skip blank anonymous slots without renumbering later ones."""
        source = (
            "{{ArticleHistory|| \r\n\t|kept|<!-- marker -->"
            "|5=|notes= |other={{nested||value}}|}}"
        )
        result = render_section0_repair(_record(source))
        assert result == (
            "{{ArticleHistory\n"
            "| 3          = kept\n"
            "| 4          = <!-- marker -->\n"
            "| 5          = \n"
            "| notes      = \n"
            "| other      = {{nested||value}}\n"
            "| maindateGA = 2020-08-07\n}}"
        )

    @staticmethod
    def test_standalone_pipe_allows_history_update() -> None:
        """Prepare a checked edit even with a lone pipe in the lead."""
        original = (
            "{{ArticleHistory\n"
            "|action1 = GAN\n"
            "|action1date = 2015年5月30日\n"
            "|action1link = Talk:偶像大師2#優良條目評選\n"
            "|action1result = listed\n"
            "|action1oldid = 35832292\n"
            "|\n"
            "|currentstatus = GA\n"
            "|dykdate = 2015年5月11日\n"
            "}}"
        )
        record = _record(original)
        identity = record["id"]
        snapshot = {
            "consistency": {
                "items": [{"repair_id": identity}],
                "repair_inputs": {identity: record},
            }
        }
        result = coordinator.prepare_snapshot_repairs(snapshot)["consistency"]
        assert result["items"][0]["repair_id"] == identity
        assert result["repair_inputs"][identity]["original_text"] == original
        assert result["section0_repairs"][identity]["text"] == (
            "{{ArticleHistory\n"
            "| action1       = GAN\n"
            "| action1date   = 2015年5月30日\n"
            "| action1link   = Talk:偶像大師2#優良條目評選\n"
            "| action1result = listed\n"
            "| action1oldid  = 35832292\n"
            "| currentstatus = GA\n"
            "| maindateGA    = 2020-08-07\n"
            "| dyk1date      = 2015-05-11\n"
            "}}"
        )


class TestRepairSnapshotCoordination(TestCase):
    """Prepare manual output only in the runtime write path."""

    @staticmethod
    def test_finished_snapshot_is_detached_from_raw_cached_inputs() -> None:
        """Retain a complete proposal without changing source facts."""
        record = _record("{{Article history}}\n{{WikiProject Video games}}\n")
        snapshot = {"consistency": {"repair_inputs": {record["id"]: record}}}
        untouched = copy.deepcopy(snapshot)
        result = coordinator.prepare_snapshot_repairs(snapshot)
        assert snapshot == untouched
        prepared = result["consistency"]["section0_repairs"][record["id"]]
        assert "2020-08-07" in prepared["text"]
        assert prepared["edit_summary"] == section0_edit_summary(record)
        assert (
            result["consistency"]["repair_inputs"]
            == snapshot["consistency"]["repair_inputs"]
        )

    @staticmethod
    def test_atomic_writer_receives_projected_snapshot() -> None:
        """Pass complete manual code to the atomic data writer."""
        record = _record("{{Article history}}\n")
        snapshot = {"consistency": {"repair_inputs": {record["id"]: record}}}
        with patch.object(coordinator, "save_snapshot") as save:
            coordinator.save_dashboard_snapshot(
                Path("snapshot.parquet"),
                snapshot,
            )
        path, result = save.call_args.args
        assert path == Path("snapshot.parquet")
        assert record["id"] in result["consistency"]["section0_repairs"]

    @staticmethod
    def test_legacy_snapshot_needs_no_repair_projection() -> None:
        """Preserve saved observations with no repair inputs."""
        snapshot = {"consistency": {"items": []}}
        assert coordinator.prepare_snapshot_repairs(snapshot) is snapshot

    @staticmethod
    def test_combined_output_budget_withholds_oversized_proposal() -> None:
        """Withhold finished code when its byte budget is full."""
        record = _record("{{Article history}}\n")
        snapshot = {"consistency": {"repair_inputs": {record["id"]: record}}}
        with patch.object(coordinator, "MAX_REPAIR_INPUT_BYTES", 1):
            result = coordinator.prepare_snapshot_repairs(snapshot)
        assert result["consistency"]["section0_repairs"] == {}

    @staticmethod
    def test_full_snapshot_budget_preserves_an_existing_readable_result() -> (
        None
    ):
        """Withhold optional output when the snapshot is full."""
        record = _record("{{Article history}}\n")
        snapshot = {"consistency": {"repair_inputs": {record["id"]: record}}}
        size = len(json.dumps(snapshot, ensure_ascii=False).encode())
        with patch.object(coordinator, "MAX_SNAPSHOT_BYTES", size + 1):
            result = coordinator.prepare_snapshot_repairs(snapshot)
        assert result["consistency"]["repair_inputs"] == {}
        assert result["consistency"]["section0_repairs"] == {}
        assert "section0_repairs" not in snapshot["consistency"]

    @staticmethod
    def test_full_snapshot_headroom_can_withhold_only_finished_headers() -> (
        None
    ):
        """Omit optional source pairs when no complete proposal fits."""
        record = _record("{{Article history}}\n")
        snapshot = {"consistency": {"repair_inputs": {record["id"]: record}}}
        blank = copy.deepcopy(snapshot)
        blank["consistency"]["section0_repairs"] = {}
        size = len(json.dumps(blank, ensure_ascii=False).encode())
        with patch.object(coordinator, "MAX_SNAPSHOT_BYTES", size):
            result = coordinator.prepare_snapshot_repairs(snapshot)
        assert result["consistency"]["section0_repairs"] == {}
        assert result["consistency"]["repair_inputs"] == {}
        assert record["id"] in snapshot["consistency"]["repair_inputs"]

    @staticmethod
    def test_optional_pairs_cannot_block_a_large_dashboard_refresh() -> None:
        """Fit complete pairs and omit unavailable finding links."""
        first = _record("{{Article history}}\n")
        second = {**first, "page_id": 3}
        second["id"] = repair_identity(second)
        snapshot = {
            "payload": "中" * 1000,
            "consistency": {
                "repair_inputs": {row["id"]: row for row in (first, second)},
                "items": [
                    {"page_id": row["page_id"], "repair_id": row["id"]}
                    for row in (first, second)
                ],
            },
        }
        original = copy.deepcopy(snapshot)
        baseline = {
            **snapshot,
            "consistency": {
                "repair_inputs": {},
                "section0_repairs": {},
                "items": [{"page_id": 1}, {"page_id": 3}],
            },
        }
        size = len(
            json.dumps(
                baseline,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode(),
        )
        with patch.object(coordinator, "MAX_SNAPSHOT_BYTES", size + 1000):
            result = coordinator.prepare_snapshot_repairs(snapshot)
        assert snapshot == original
        inputs = result["consistency"]["repair_inputs"]
        assert list(inputs) == [first["id"]]
        assert set(inputs) == set(result["consistency"]["section0_repairs"])
        assert (
            len(
                json.dumps(
                    result,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode(),
            )
            <= size + 1000
        )
        for finding in result["consistency"]["items"]:
            if "repair_id" in finding:
                assert finding["repair_id"] in inputs
            else:
                assert finding["page_id"] == second["page_id"]
