"""Verify the copyright and AI-removal lists against local fixtures."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from unittest import TestCase

from wiki_fixtures import offline_site

from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki.project_alert_submissions import (
    SUBMISSION_BOARDS,
    match_llmprod_submission,
    parse_llmprod,
    parse_submissions,
)


def _board(kind: str, text: str) -> SourcePage:
    """Prepare a submission fixture.

    Returns:
        The supplied board wikitext with a fixed revision identity.
    """
    title = SUBMISSION_BOARDS[kind]
    return SourcePage(
        title,
        4,
        redirect=False,
        revision=RevisionContent(
            41,
            title,
            95694302,
            dt.datetime(2026, 11, 29, tzinfo=dt.UTC),
            "f" * 40,
            text,
        ),
    )


class TestProjectAlertSubmissions(TestCase):
    """Keep active nominations and their opening evidence."""

    @staticmethod
    def test_copyvio_has_dated_signed_rows_and_ignores_closures() -> None:
        """Reject marked closures and read the opening signature."""
        source = _board(
            "copyvio",
            "{{/header}}\n== List ==\n===11月7日===\n"
            "* {{CopyvioEntry|1=Game  page|time=1794657379}} — "
            "[[User:Nominator|Display]] 2026年11月7日 (六) 11:56 (UTC)\n"
            "*:{{CopyvioEntry|1=Reply}} — [[User:Other]] "
            "2026年11月7日 (六) 13:00 (UTC)\n"
            "* <s>{{CopyvioEntry|1=Reviewed}} — [[User:Closer]] "
            "2026年11月7日 (六) 14:00 (UTC)</s>\n"
            "* {{CopyvioEntry|1=Invalid|invalid=1}} — [[User:Closer]] "
            "2026年11月7日 (六) 14:01 (UTC)\n"
            "* {{CopyvioEntry|1=Unsigned|time=1794657379}}\n"
            "===11月28日===\n* {{CopyvioEntry\n|1=Reviewed\n|time=1796474761\n"
            "}} — [[Special:Contribs/New_user|C]] "
            "2026年11月28日 (六) 12:46 (UTC)\n",
        )
        entries = parse_submissions(
            offline_site(),
            "copyvio",
            source,
            titles={"Game page", "Reviewed", "Reply", "Invalid", "Unsigned"},
        )

        assert set(entries) == {"Game page", "Reviewed"}
        (game,) = entries["Game page"]
        assert game.started_at == dt.datetime(
            2026,
            11,
            7,
            11,
            56,
            tzinfo=dt.UTC,
        )
        assert game.nominator == "Nominator"
        assert game.discussion_title == f"{source.title}#Game_page"
        assert game.section == "Game_page"
        assert game.discussion_kind == "discussion"
        (reviewed,) = entries["Reviewed"]
        assert reviewed.nominator == "New user"
        assert reviewed.discussion_title == f"{source.title}#11月28日"

    @staticmethod
    def test_llmprod_limits_scope_and_deduplicates_submissions() -> None:
        """Keep selected articles with an unstruck board row."""
        first_report = (
            "* {{LLMPRVEntry|1=Game|time=1795502958}} — "
            "[[User:Reporter|Alias]] 2026年11月19日 (四) 06:49 (UTC)\n"
        )
        source = _board(
            "llmprod",
            f"{{{{/header}}}}\n=== 11月19日 ===\n{first_report}{first_report}"
            "* {{LLMPRVEntry|1=Template:Game template}} — [[User:Reporter]] "
            "2026年11月19日 (四) 07:00 (UTC)\n"
            "* {{LLMPRVEntry|1=Unmarked page}} — [[User:Reporter]] "
            "2026年11月19日 (四) 07:01 (UTC)\n"
            "=== 11月28日 ===\n* {{LLMPRVEntry|1=Game|time=1796320800}} — "
            "[[User talk:Second]] 2026年11月28日 (六) 18:00 (UTC)\n",
        )
        entries = parse_submissions(
            offline_site(),
            "llmprod",
            source,
            titles={"Game", "Template:Game template"},
        )

        assert set(entries) == {"Game"}
        first, second = entries["Game"]
        assert first.nominator == "Reporter"
        assert first.discussion_title == f"{source.title}#Game"
        assert second.nominator == "Second"
        assert second.discussion_title == f"{source.title}#11月28日"

        tag = parse_llmprod("{{Prod llm/dated|timestamp=20261128180035}}")
        assert tag is not None
        assert match_llmprod_submission((first, second), tag) == (second,)
        assert not match_llmprod_submission((first,), tag)
        competing = replace(second, nominator="Another reporter")
        assert not match_llmprod_submission((second, competing), tag)
        undated = replace(tag, started_at=None)
        assert not match_llmprod_submission((first, second), undated)

    @staticmethod
    def test_llmprod_uses_only_the_applied_tag_stamp_and_reason() -> None:
        """Read the substituted template without accepting examples."""
        example = (
            "<!-- {{Prod llm/dated|timestamp=20261128000000}} -->\n"
            "<nowiki>{{Prod llm/dated}}</nowiki>\n"
            "<s>{{Prod llm/dated}}</s>\n"
            "{{tl|{{Prod llm/dated}}}}\n"
            "{{Prod llm|reason=Needs substitution}}\n"
        )
        assert parse_llmprod(example) is None
        evidence = parse_llmprod(
            example + "{{Prod llm/dated\n"
            "|concern=[[Wikipedia:人工智能布告板#Case|Noticeboard topic]]\n"
            "|timestamp=20261119064918\n}}\n"
        )
        assert evidence is not None
        assert evidence.started_at == dt.datetime(
            2026,
            11,
            19,
            6,
            49,
            18,
            tzinfo=dt.UTC,
        )
        assert evidence.reason == "Noticeboard topic"

        unknown = parse_llmprod("{{Prod llm/dated|timestamp=20261131010000}}")
        assert unknown is not None
        assert unknown.started_at is None
