"""Render issue links and source notices from saved layouts."""

# Preserve audited Chinese wikitext punctuation.
# ruff: file-ignore[ambiguous-unicode-character-string]

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import mwparserfromhell

from shared.newsletter import DRAFT_HEADINGS

if TYPE_CHECKING:
    import datetime as dt

    from shared.newsletter import Issue

_SOURCE_NOTICE = re.compile(
    r"(?:<br\s*/?>|\{\{pb\}\})可於"
    r"(?:\[\[toolforge:aranami/newsletter/[^\s|\]]*\|此處\]\]"
    r"|\[\{\{fullurl:toolforge:aranami/newsletter/\|issue=[^\s|}]+"
    r"\}\} 此處\])參看自動生成的wikitext文字。"
)


def main_page_styles(text: str) -> str:
    """Update only known presentation markup in saved issue layouts.

    Returns:
        A fluid masthead with the skin's foreground and link colors.
    """
    background = (
        '<div style="position: relative; overflow: hidden;">\n'
        '<div class="skin-invert" style="position: absolute; z-index: 0; '
        "top: 0; right: 0; bottom: 0; left: 0; background-color: #ccf7e6;"
        '" role="presentation" aria-hidden="true"></div>\n'
    )
    row = (
        "display: flex; flex-wrap: wrap; gap: 5px; align-items: center; "
        "justify-content: center; "
    )
    padding = "padding: 1em; text-align: center; word-break: keep-all;"
    responsive = (
        "padding: min(1em, 7%); text-align: center; "
        "word-break: keep-all; overflow-wrap: anywhere;"
    )
    foreground = '<div style="position: relative; z-index: 1; ' + row
    return (
        text
        .replace(
            "width: clamp(264px, 100%, 750px);",
            "width: 100%; max-width: 750px;",
            1,
        )
        .replace(
            '<div style="background-color: rgba(60, 204, 162, 0.06); '
            'color: inherit;">\n'
            f'<div style="{row}{responsive}">',
            background + foreground + responsive + '">',
            1,
        )
        .replace(foreground + padding, foreground + responsive, 1)
        .replace(
            "gap: 15px; box-sizing: border-box; padding: 2em;",
            "gap: 15px; padding: clamp(1em, 4vw, 2em);",
            1,
        )
        .replace(
            "border-bottom: 1px solid #a2a9b1;",
            "border-bottom: 1px solid var(--border-color-base, #a2a9b1);",
        )
        .replace(
            'style="margin-bottom: inherit;"', 'style="margin-bottom: 0;"'
        )
    )


def cutoff_badge(day: dt.date | None, *, supplement: str = "") -> str:
    """Format a coverage date before a newsletter introduction.

    Returns:
        A badge and two spaces, including any separate coverage note.
    """
    label = (
        f"截至{day.year}年{day.month}月{day.day}日"
        if day is not None
        else "截止日期待補"
    )
    return f"{{{{Badge|{label}{supplement}}}}}  "


def draft_source_link(issue: str, label: str) -> str:
    """Point to the draft using an issue value or its saved layout slot.

    Returns:
        A banner line with a query separate from the interwiki path.
    """
    return (
        "<br>可於[{{fullurl:toolforge:aranami/newsletter/"
        f"|issue={issue}#{DRAFT_HEADINGS[label]}"
        "}} 此處]參看自動生成的wikitext文字。"
    )


def newsletter_source_banner(text: str, label: str) -> str:
    """Link the leading draft notice to its generated source.

    Args:
        text: Saved source with its original top-level draft banner.
        label: Destination draft label in the newsletter interface.

    Returns:
        Source with the automatic-draft link appended once to the first
        mbox text. Other parameters, whitespace, and authored text stay
        intact; missing or nested-only banners leave source unchanged.
    """
    code = mwparserfromhell.parse(text)
    for template in code.filter_templates(recursive=False):
        if not template.name.matches("mbox"):
            continue
        if template.has("text"):
            parameter = template.get("text")
            original = str(parameter.value)
            clean = _SOURCE_NOTICE.sub("", original)
            content = clean.rstrip()
            notice = draft_source_link("@@aranami:issue@@", label)
            value = content + notice + clean[len(content) :]
            if value != original:
                parameter.value = value
        break
    return str(code)


def issue_contents(text: str, issue: Issue) -> str:
    """Adapt the prepared contents to January's combined annual feature.

    Args:
        text: Validated main layout with issue metadata slots.
        issue: Destination publication month.

    Returns:
        The prepared layout, omitting January's separate interview link.
    """
    if issue.month != 1:
        return re.sub(
            r"(/簡訊/@@aranami:issue@@/專題\|)"
            r"專題報導兼訪談：\d{4}年年終回顧",
            r"\g<1>專題報導：<待定>",
            text,
        )
    text = re.sub(
        r"^\*[^\r\n]*?/簡訊/@@aranami:issue@@/訪談\|[^\r\n]*\r?\n",
        "",
        text,
        flags=re.MULTILINE,
    )
    return re.sub(
        r"(/簡訊/@@aranami:issue@@/專題\|)[^\]\r\n]*",
        rf"\g<1>專題報導兼訪談：{issue.year - 1}年年終回顧",
        text,
    )
