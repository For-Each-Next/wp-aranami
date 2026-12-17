"""Verify selectable newsletter wikitext stays escaped and localized."""

from __future__ import annotations

import re
import unittest
from base64 import b64decode
from copy import deepcopy
from gzip import decompress
from html import escape, unescape
from json import loads
from urllib.parse import parse_qs, unquote, urlsplit

from shared.newsletter import Issue
from updater.services.newsletter import render_issue
from webservice.pages import render_newsletter


def _issue(*, available: bool = True) -> dict[str, object]:
    """Return collected data pages with adversarial source text."""
    return {
        "issue": "2027-01",
        "period": "2026-10-01 \u2013 2026-12-31",
        "available": available,
        "complete": False,
        "updated_at": "2027-01-01T00:00:00+00:00" if available else None,
        "pages": [
            {
                "title": "WikiProject:電子遊戲/簡訊/2027-01" + suffix,
                "url": "https://zh.wikipedia.org/wiki/Fixture" + suffix,
                "text": (
                    "\n{{模板|標題}}\n</textarea><script>alert(1)</script>"
                ),
                "label": suffix,
            }
            for suffix in ("", "/特優內容", "/宣告")
        ],
        "sources": [
            {
                "label": "來源 & revision",
                "url": "https://zh.wikipedia.org/w/index.php?oldid=123",
            },
        ],
    }


class NewsletterPresentationTests(unittest.TestCase):
    """Exercise selectable source displays and interface locales."""

    @staticmethod
    def _display_pages(value: dict) -> list:
        """Use the page order with announcements above quality.

        Returns:
            Expected page objects in screen order.
        """
        pages = value["pages"]
        return [pages[0], pages[2], pages[1]]

    def test_introduction_links_the_newsletter_in_every_locale(self) -> None:
        """Link the newsletter in the localized introduction."""
        for locale, before, name, after in (
            (
                "en",
                "Generate ",
                "WikiProject Video Games Newsletter",
                " page templates with some fields prefilled.",
            ),
            (
                "zh-hans",
                "生成",
                "电子游戏专题简讯",
                "页面模板\uff0c预填写部分资料。",
            ),
            (
                "zh-hant",
                "生成",
                "電子遊戲專題簡訊",
                "頁面模板\uff0c預填部分資料。",
            ),
        ):
            with self.subTest(locale=locale):
                output = render_newsletter(_issue(), locale)
                intro = re.search(
                    r"<div data-newsletter-content>\s*"
                    r'<p class="page-description">(.*?)</p>',
                    output,
                    re.DOTALL,
                )[1]
                link = re.fullmatch(
                    re.escape(before)
                    + r'<a href="([^"]+)">'
                    + re.escape(name)
                    + "</a>"
                    + re.escape(after),
                    intro,
                )
                assert link is not None
                target = urlsplit(unescape(link[1]))
                assert target.scheme == "https"
                assert target.netloc == "zh.wikipedia.org"
                assert (
                    unquote(target.path) == "/wiki/WikiProject:电子游戏/简讯"
                )

    def test_editorial_pages_have_localized_copy_controls(self) -> None:
        """Show ordinary and January drafts in every locale."""
        for value, suffixes in (
            ("2027-01", ("專題",)),
            ("2027-04", ("專題", "訪談")),
        ):
            issue = Issue.parse(value)
            result = render_issue(issue, {"issue": value, "available": True})
            assert [item["label"] for item in result["pages"][3:]] == list(
                suffixes,
            )
            for locale, feature, interview in (
                ("en", "Feature", "Interview"),
                ("zh-hans", "专题报道", "访谈"),
                ("zh-hant", "專題報導", "訪談"),
            ):
                with self.subTest(issue=value, locale=locale):
                    output = render_newsletter(result, locale)
                    assert f'newsletter-heading-4">{feature}</h2>' in output
                    assert (
                        f'newsletter-heading-5">{interview}</h2>' in output
                    ) == (issue.month != 1)
                    assert output.count("data-newsletter-copy=") == (
                        len(issue.draft_suffixes)
                    )

    @staticmethod
    def test_collection_evidence_is_retained_without_display() -> None:
        """Keep saved source evidence outside the draft interface."""
        main = {
            "label": "Original source",
            "url": "https://zh.wikipedia.org/w/index.php?oldid=41",
        }
        news = {
            "label": "Template:Itn",
            "url": "https://zh.wikipedia.org/w/index.php?oldid=42",
        }
        history = {
            "label": "Wikipedia:历史上的今天/10月18日",
            "url": "https://zh.wikipedia.org/w/index.php?oldid=43",
        }
        facts = {
            "issue": "2027-01",
            "available": True,
            "observation_end": "2026-10-16",
            "sources": [main],
            "homepage_sources": {
                "news": {"sources": [news, {**main, "label": "Duplicate"}]},
                "history": {"sources": [history, news]},
            },
        }
        original = deepcopy(facts)
        result = render_issue(Issue.parse("2027-01"), facts)
        assert result["sources"] == [main, news, history]
        assert result["data_through"] == "2026-10-15"
        assert render_issue(Issue.parse("2027-01"))["data_through"] is None
        output = render_newsletter(result, "en")
        assert all("metadata" not in page for page in result["pages"])
        assert "data-newsletter-metadata" not in output
        assert "oldid=41" not in output
        assert "oldid=42" not in output
        assert "oldid=43" not in output
        assert "newsletter-sources" not in output
        assert facts == original

    def test_selectable_drafts_escape_and_round_trip_wikitext(self) -> None:
        """Keep wiki source intact without creating active HTML."""
        value = _issue()
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                output = render_newsletter(value, locale)
                displays = re.findall(
                    r"<textarea\b([^>]*)>(.*?)</textarea>",
                    output,
                    re.DOTALL,
                )
                assert len(displays) == len(value["pages"])
                for index, ((attributes, text), page) in enumerate(
                    zip(displays, self._display_pages(value), strict=True),
                    start=1,
                ):
                    assert "readonly" in attributes
                    classes = re.search(r'class="([^"]+)"', attributes)
                    assert classes is not None
                    assert "ui-text-area__textarea" in classes[1].split()
                    assert 'lang="zh"' in attributes
                    assert "data-newsletter-wikitext" in attributes
                    assert f'id="newsletter-text-{index}"' in attributes
                    assert (
                        f'aria-labelledby="newsletter-heading-{index} '
                        f'newsletter-code-label-{index}"' in attributes
                    )
                    # HTML consumes the textarea's first newline.
                    assert unescape(text.removeprefix("\n")) == page["text"]
                    assert (
                        '<span class="cdx-accordion__header__title">'
                        f'<span id="newsletter-code-label-{index}" lang="zh">'
                        f"{escape(page['title'])}</span></span>" in output
                    )
                    assert f'href="#newsletter-page-{index}"' in output
                assert 'href="#newsletter-code-label-' not in output
                accordions = re.findall(
                    r'<details\b([^>]*class="[^"]*newsletter-code[^"]*"[^>]*)>',
                    output,
                )
                assert len(accordions) == len(displays)
                assert all(" open" not in item for item in accordions)
                identifiers = re.findall(r'\bid="([^"]+)"', output)
                assert len(identifiers) == len(set(identifiers))
        assert "<script>alert(1)</script>" not in output
        assert 'action="/newsletter/" method="get"' in output
        assert '<fieldset id="newsletter-issue"' in output
        assert 'type="radio"' in output
        assert 'name="issue"' in output
        assert 'value="2027-01"' in output
        assert re.search(
            r'type="module" src="/newsletter\.js\?v=[a-f0-9]{64}"',
            output,
        )
        assert value["period"] not in output
        assert "oldid=123" not in output
        assert output.count("data-newsletter-copy=") == len(displays)
        assert "newsletter-destination" not in output
        assert "<pre" not in output

    def test_missing_data_in_all_locales(self) -> None:
        """Show collection status without empty templates."""
        for locale, heading, notice in (
            ("en", "Video games newsletter drafts", "Draft unavailable."),
            ("zh-hans", "电子游戏专题简讯草稿", "暂未取得草稿。"),
            ("zh-hant", "電子遊戲專題簡訊草稿", "暫未取得草稿。"),
        ):
            with self.subTest(locale=locale):
                output = render_newsletter(_issue(available=False), locale)
                assert heading in output
                assert notice in output
                assert f'name="lang" value="{locale}"' in output
                assert "<textarea " not in output
                assert "data-newsletter-copy=" not in output
                assert "source-updated" not in output
                assert "{{模板|標題}}" not in output

    def test_copy_and_native_wiki_links_have_independent_actions(
        self,
    ) -> None:
        """Keep copying, viewing, and manual editing independent."""
        for locale, copy_label, view_label, edit_label in (
            ("en", "Copy code", "View page", "Edit page"),
            ("zh-hans", "复制代码", "查看页面", "编辑页面"),
            ("zh-hant", "複製代碼", "查看頁面", "編輯頁面"),
        ):
            with self.subTest(locale=locale):
                value = _issue()
                value["pages"][0]["title"] += ' " & <Test>'
                output = render_newsletter(value, locale)
                buttons = re.findall(
                    r'<button\b([^>]*data-newsletter-copy="[^"]+"[^>]*)>'
                    r"(.*?)</button>",
                    output,
                    re.DOTALL,
                )
                links = re.findall(
                    r'<a\b([^>]*class="ui-button[^"]*"[^>]*)>'
                    r"(.*?)</a>",
                    output,
                    re.DOTALL,
                )
                assert len(buttons) == len(value["pages"])
                assert len(links) == 2 * len(value["pages"])
                for copy, view, edit, page in zip(
                    buttons,
                    links[::2],
                    links[1::2],
                    self._display_pages(value),
                    strict=True,
                ):
                    for (attributes, text), label, action, weight in (
                        (copy, copy_label, "default", "normal"),
                        (view, view_label, "default", "normal"),
                        (edit, edit_label, "progressive", "primary"),
                    ):
                        assert unescape(text).strip() == label
                        classes = re.search(r'class="([^"]+)"', attributes)
                        assert classes is not None
                        assert {
                            "ui-button",
                            f"ui-button--action-{action}",
                            f"ui-button--weight-{weight}",
                        } <= set(classes[1].split())
                    assert "hidden" not in copy[0]
                    for link in (view, edit):
                        assert "hidden" not in link[0]
                        assert "data-newsletter-copy=" not in link[0]
                        assert "ui-button--fake-button--enabled" in link[0]
                        target = re.search(r'href="([^"]+)"', link[0])
                        assert target is not None
                        url = urlsplit(unescape(target[1]))
                        assert url.scheme == "https"
                        assert url.netloc == "zh.wikipedia.org"
                        if link == view:
                            assert unescape(target[1]) == page["url"]
                            assert not url.query
                        else:
                            assert unquote(url.path) == (
                                "/wiki/" + page["title"].replace(" ", "_")
                            )
                            assert "%F0%9F%8C%8A" in url.query
                            summary = (
                                "[[toolforge:aranami/newsletter/|简讯资料]] "
                                "[[toolforge:aranami|🌊]]"
                            )
                            assert parse_qs(url.query) == {
                                "action": ["edit"],
                                "summary": [summary],
                            }
                assert "data-newsletter-edit=" not in output
                assert "newsletter-destination" not in output
                assert "built-in method" not in unescape(output)

    def test_editor_handoff_carries_the_selected_draft(self) -> None:
        """Keep the editor link and its draft packet in agreement."""
        value = _issue()
        value["draft_history"] = {"selected_date": "2026-12-12"}
        value["pages"][0]["text"] += "\r\n<!-- native newline -->\r"
        output = render_newsletter(value, "zh-hant")
        assert 'href="/aranami-helper.user.js"' in output
        links = re.findall(
            r'data-newsletter-open="([^"]+)" data-newsletter-packet="([^"]+)"',
            output,
        )
        for (url, encoded), draft in zip(
            links,
            self._display_pages(value),
            strict=True,
        ):
            packet = loads(decompress(b64decode(encoded)))
            schema = 2
            assert packet["schema"] == schema
            action = packet["action"]
            query = parse_qs(urlsplit(unescape(url)).query)
            assert query == {
                "title": [draft["title"]],
                "aranami-action-id": [action["id"]],
                "useskin": ["monobook"],
                "safemode": ["1"],
                "action": ["edit"],
            }
            assert action["type"] == "edit_newsletter"
            assert action["title"] == draft["title"]
            assert action["text"] == draft["text"].replace(
                "\r\n", "\n"
            ).replace(
                "\r",
                "\n",
            )
            assert action["edit_summary"] == (
                "[[toolforge:aranami/newsletter/|2026年12月12日资料]] "
                "[[toolforge:aranami|🌀]]"
            )
        value["pages"][0]["title"] = "WikiProject:電子遊戲/簡訊/2027-04"
        mismatched = render_newsletter(value, "zh-hant")
        assert mismatched.count("data-newsletter-packet=") == len(links) - 1

    def test_edit_summaries_use_selected_or_draft_data_dates(
        self,
    ) -> None:
        """Keep summaries Chinese and tied to the actual draft date."""
        for locale in ("en", "zh-hans", "zh-hant"):
            for archived in (False, True):
                with self.subTest(locale=locale, archived=archived):
                    value = _issue()
                    value["data_through"] = "2026-10-15"
                    value["pages"][-1]["data_through"] = "2026-09-30"
                    if archived:
                        value["draft_history"] = {
                            "dates": ["2026-10-14"],
                            "selected_date": "2026-10-14",
                            "generated_at": "2027-01-01T00:00:00+00:00",
                        }
                    output = render_newsletter(value, locale)
                    targets = re.findall(
                        r'<a class="ui-button[^"]*" href="([^"]+)"',
                        output,
                    )
                    assert [unescape(target) for target in targets[::2]] == [
                        page["url"] for page in self._display_pages(value)
                    ]
                    day = "2026年10月14日" if archived else "2026年10月15日"
                    expected = [day, "2026年9月30日", day]
                    for target, day in zip(
                        targets[1::2],
                        expected,
                        strict=True,
                    ):
                        summary = (
                            f"[[toolforge:aranami/newsletter/|{day}资料]] "
                            "[[toolforge:aranami|🌊]]"
                        )
                        assert parse_qs(urlsplit(unescape(target)).query) == {
                            "action": ["edit"],
                            "summary": [summary],
                        }

    def test_issue_radios_preserve_native_submission_fallback(
        self,
    ) -> None:
        """Keep the issue radios usable before script enhancement."""
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                value = _issue()
                output = render_newsletter(value, locale)
                assert 'type="submit"' in output
                assert "hidden data-newsletter-issue-form" not in output
                assert value["period"] not in output
                assert value["updated_at"] not in output
                for removed in (
                    "source-updated",
                    "newsletter-guidance",
                    "newsletter-editorial",
                    "newsletter-edit-help",
                    "newsletter-quarter-help",
                ):
                    assert removed not in output
                assert (
                    'class="cdx-radio__input" type="radio" '
                    'name="issue" value="2027-01" '
                    "checked required>" in output
                )
                assert 'class="cdx-radio cdx-radio--inline"' in output
                assert 'for="newsletter-choice-2027-01"' in output
                assert 'name="date"' not in output
                issue_form = re.search(
                    r"<form[^>]*data-newsletter-issue-form>(.*?)</form>",
                    output,
                    re.DOTALL,
                )
                assert issue_form is not None
                submit = re.search(
                    r'<button type="submit"([^>]*)>',
                    issue_form[1],
                )
                assert submit is not None
                assert "hidden" not in submit[1]
                assert (
                    '<div class="ui-message ui-message--warning '
                    'ui-message--inline" role="status" hidden '
                    "data-newsletter-load-status" in output
                )
                assert '<div class="ui-message__content"></div>' in output
                assert "newsletter-code-label" in output
                identifiers = set(re.findall(r'\bid="([^"]+)"', output))
                for reference in re.findall(
                    r'aria-(?:labelledby|describedby)="([^"]+)"',
                    output,
                ):
                    assert set(reference.split()) <= identifiers
                assert output.count("data-newsletter-wikitext") == len(
                    value["pages"],
                )

    def test_daily_calendar_keeps_the_saved_date_and_actual_generation_time(
        self,
    ) -> None:
        """Group the GET controls and retain date evidence."""
        for locale, query, label, through, generated in (
            ("en", "Query", "Data date", "Data as of", "Generated"),
            ("zh-hans", "查询", "数据日期", "数据截至", "生成于"),
            ("zh-hant", "查詢", "資料日期", "資料截至", "產生於"),
        ):
            with self.subTest(locale=locale):
                value = _issue()
                value["draft_history"] = {
                    "dates": ["2026-10-30", "2026-10-28"],
                    "selected_date": "2026-10-30",
                    "generated_at": "2026-10-31T00:04:05+00:00",
                }
                output = render_newsletter(value, locale)
                panel = re.search(
                    r'<details class="newsletter-query cdx-accordion '
                    r'cdx-accordion--separation-outline" open>'
                    r"(.*?)</details>",
                    output,
                    re.DOTALL,
                )
                assert panel is not None
                assert (
                    '<span class="cdx-accordion__header__title">'
                    f"{query}</span>" in panel[1]
                )
                form = re.search(
                    r'<form class="newsletter-date-controls"([^>]*)>'
                    r"(.*?)</form>",
                    panel[1],
                    re.DOTALL,
                )
                assert form is not None
                assert 'action="/newsletter/" method="get"' in form[1]
                assert "hidden" not in form[1]
                assert 'name="date" type="date"' in form[2]
                assert 'value="2026-10-30"' in form[2]
                assert 'min="2026-01-01" max="2026-12-31"' in form[2]
                assert 'name="issue" value="2027-01"' in form[2]
                assert f'name="lang" value="{locale}"' in form[2]
                assert re.search(
                    r'<noscript><button\b[^>]*type="submit"[^>]*>'
                    r".*?</button></noscript>",
                    form[2],
                )
                assert label in form[2]
                assert "data-newsletter-calendar" not in form[2]
                assert output.count('name="date"') == 1
                assert 'name="feature_date"' not in output
                assert through in output
                assert generated in output
                assert 'datetime="2026-10-30"' in output
                assert 'datetime="2026-10-31T00:04:05+00:00"' in output
                assert "2026-10-31 00:04:05" in output
                assert " UTC" not in output
                issue_form = re.search(
                    r"<form[^>]*data-newsletter-issue-form>(.*?)</form>",
                    panel[1],
                    re.DOTALL,
                )
                assert issue_form is not None
                assert issue_form.end() < form.start()
                assert '<fieldset id="newsletter-issue"' in issue_form[1]
                assert 'name="date"' not in issue_form[1]
                assert re.search(
                    r'<noscript><button\b[^>]*type="submit"[^>]*>'
                    r".*?</button></noscript>",
                    issue_form[1],
                )

    def test_missing_daily_date_never_displays_another_saved_draft(
        self,
    ) -> None:
        """Show archive gaps without empty source displays."""
        for locale, notice in (
            ("en", "Draft unavailable."),
            ("zh-hans", "暂未取得草稿。"),
            ("zh-hant", "暫未取得草稿。"),
        ):
            with self.subTest(locale=locale):
                value = _issue(available=False)
                value["draft_history"] = {
                    "dates": ["2026-10-28", "2026-10-30"],
                    "selected_date": "2026-10-29",
                    "generated_at": None,
                }
                output = render_newsletter(value, locale)
                assert notice in output
                assert 'value="2026-10-29"' in output
                assert "newsletter-date-controls" in output
                assert "data-newsletter-wikitext" not in output
                assert "newsletter-observation" not in output

    @staticmethod
    def test_graphs_stay_in_the_draft_source() -> None:
        """Keep the graph data in copyable code without downloads."""
        value = _issue()
        chart = '{{#invoke:PJ:VG/NL/graph|new_articles|data={"GA":3} }}'
        value["pages"][2]["text"] = chart
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_newsletter(value, locale)
            assert chart in unescape(output)
            assert "newsletter-figures" not in output
            assert "data-newsletter-chart-src" not in output
            assert "/newsletter/charts/" not in output

    @staticmethod
    def test_legacy_issue_does_not_claim_a_daily_archive() -> None:
        """Keep legacy output without inventing saved dates."""
        output = render_newsletter(_issue(), "en")
        assert "newsletter-data-date" not in output
        assert "newsletter-observation" not in output
        assert "data-newsletter-wikitext" in output


if __name__ == "__main__":
    unittest.main()
