"""Verify language choices and assessment fallbacks."""

from __future__ import annotations

import re
import tempfile
import unittest
from html import unescape
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient
from status_fixtures import status_snapshot
from test_consistency_presentation import consistency_snapshot

from shared.config import routine_configuration
from webservice.pages import (
    _Page,
    render_dashboard,
    render_monitor,
)
from webservice.presentation import (
    Interface,
    article_extract,
    assessment_code,
    title_url,
)
from webservice.server import create_app

# Exact HTTP codes and authored labels define these contracts.
# ruff: file-ignore[magic-value-comparison, import-private-name]


class InterfaceLocaleTests(unittest.TestCase):
    """Keep explicit preferences independent of negotiated defaults."""

    def setUp(self) -> None:
        """Create an isolated application without live sources."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name)
        self.client = TestClient(create_app(self.runtime))
        self.addCleanup(self.client.close)

    def test_query_cookie_and_header_precedence(self) -> None:
        """Persist a locale across routes and allow overrides."""
        for locale, tag in (
            ("en", "en"),
            ("zh-hans", "zh-Hans"),
            ("zh-hant", "zh-Hant-TW"),
        ):
            self.client.cookies.clear()
            response = self.client.get(
                f"/about/?lang={locale}",
                headers={"Accept-Language": "fr,zh-TW;q=0.8"},
            )
            assert response.status_code == 200
            assert response.headers["Content-Language"] == tag
            assert f'<html lang="{tag}">' in response.text
            cookie = response.headers["set-cookie"]
            assert "Max-Age=31536000" in cookie
            assert "HttpOnly" in cookie
            assert "SameSite=lax" in cookie
            assert "Cookie" in response.headers["Vary"]
            for route in ("/", "/logs/", "/about/", "/monitor/", "/api/live"):
                next_page = self.client.get(
                    route,
                    headers={"Accept-Language": "en"},
                )
                assert next_page.headers["Content-Language"] == (
                    "zh-Hant" if locale == "zh-hant" else tag
                )
            changed = self.client.get("/about/?lang=en")
            assert changed.headers["Content-Language"] == "en"
            assert (
                self.client.get("/logs/").headers["Content-Language"] == "en"
            )
        self.client.cookies.clear()
        negotiated = self.client.get(
            "/about/",
            headers={"Accept-Language": "zh-TW"},
        )
        assert negotiated.headers["Content-Language"] == "zh-Hant-TW"
        assert "set-cookie" not in negotiated.headers

    def test_about_credits_the_advanced_condition_design(self) -> None:
        """Name PetScan as the interface reference in each language."""
        for locale, label in (
            ("en", "Design reference for the advanced condition dialog"),
            ("zh-hans", "高级条件界面参考"),
            ("zh-hant", "進階條件介面參考"),
        ):
            output = self.client.get(f"/about/?lang={locale}").text
            assert (
                f'<li>{label} · <a href="https://petscan.toolforge.org/">'
                "PetScan</a> · Magnus Manske</li>"
            ) in output

    def test_regional_chinese_keeps_native_ui_and_converts_content(
        self,
    ) -> None:
        """Retain Taiwan and Hong Kong rules behind script choices."""
        for browser, tag, variant, expected in (
            ("zh-Hant-TW", "zh-Hant-TW", "zh-tw", "裡"),
            ("zh-Hant-HK", "zh-Hant-HK", "zh-hk", "裏"),
            ("zh-HK", "zh-Hant-HK", "zh-hk", "裏"),
        ):
            with self.subTest(browser=browser):
                self.client.cookies.clear()
                page = self.client.get(
                    "/about/?lang=zh-hant",
                    headers={"Accept-Language": browser},
                )
                assert page.headers["Content-Language"] == tag
                assert re.search(
                    r'href="/assets/icons/report-icons\.svg\?v=[a-f0-9]{64}#language"',
                    page.text,
                )
                assert "繁体中文" in page.text
                language, text = article_extract(
                    {"extract_hant": "裏"},
                    variant,
                )
                assert language == variant
                assert text == expected
                saved = {
                    "extract_hant": "通用文字",
                    "extract_tw": "臺灣用語",
                    "extract_hk": "香港用語",
                }
                assert article_extract(saved, variant)[1] == (
                    "臺灣用語" if variant == "zh-tw" else "香港用語"
                )
                partial = {
                    "extract_zh": "里面遊戲。",
                    "extract_hant": None,
                    "extract_tw": None,
                    "extract_hk": None,
                }
                assert article_extract(partial, variant) == (
                    variant,
                    f"{expected}面遊戲。",
                )
                partial["extract_zh"] = None
                assert article_extract(partial, variant) == (variant, None)
                partial["extract"] = "里面游戏。"
                assert article_extract(partial, variant) == (
                    variant,
                    f"{expected}面遊戲。",
                )
                assert article_extract(partial, "zh") == ("zh", None)

    @staticmethod
    def test_partial_introduction_can_supply_other_scripts() -> None:
        """Prefer the original over a different saved script."""
        partial = {"extract": None, "extract_hant": "遊戲與音樂。"}
        assert article_extract(partial, "en") == (
            "zh-hans",
            "游戏与音乐。",
        )
        partial["extract_zh"] = "原文。"
        assert article_extract(partial, "zh-hans") == ("zh-hans", "原文。")

    def test_language_links_retain_route_and_query(self) -> None:
        """Keep filters and page number when changing script."""
        params = (
            "task=consistency_history&sort=title&order=desc&page=2"
            "&q=Game&quality=B"
        )
        language_links = r'<a href="([^"]+)" lang="(?:en|zh-Hans|zh-Hant)"'
        with patch(
            "webservice.server._PublicViews._dashboard",
            return_value=consistency_snapshot(),
        ):
            response = self.client.get("/checks/?" + params + "&lang=en")
        assert response.status_code == 200
        links = re.findall(language_links, response.text)
        assert len(links) == 3
        for link in links:
            target = urlsplit(unescape(link))
            assert target.path == "/checks/"
            values = parse_qs(target.query)
            assert values["page"] == ["2"]
            assert values["q"] == ["Game"]
            assert values["quality"] == ["B"]
            assert values["order"] == ["desc"]
            assert len(values["lang"]) == 1
        output = self.client.get("/about/?path=unused&lang=zh-Hant").text
        links = re.findall(language_links, output)
        assert len(links) == 3
        assert all(
            urlsplit(unescape(link)).path == "/about/" for link in links
        )
        assert 'aria-current="page">' in output

    def test_invalid_choices_do_not_poison_preferences(self) -> None:
        """Ignore unsupported or repeated explicit language tags."""
        for query in (
            "lang=invalid",
            "lang=en&lang=zh-hant",
            "lang=%3Cscript%3E",
        ):
            response = self.client.get(
                "/about/?" + query,
                headers={"Accept-Language": "zh-CN"},
            )
            assert response.headers["Content-Language"] == "zh-Hans"
            assert "set-cookie" not in response.headers
        assert not any(self.runtime.iterdir())


class AssessmentFallbackTests(unittest.TestCase):
    """Translate grades while retaining Chinese source titles."""

    @staticmethod
    def test_publication_content_shows_only_its_destination() -> None:
        """Keep page titles free of redundant task subtitles."""
        definitions = routine_configuration()["routines"]
        template = status_snapshot()["publications"]["target"]
        records = {
            title: {**template, "task_id": routine, "title": title}
            for routine in ("assessment_lists", "enwp_key_articles")
            for title in definitions[routine]["pages"].values()
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            empty = render_monitor(None, locale, report="assessment_lists")
            assert interface.text("observability.no_publications") in empty
            for routine in ("assessment_lists", "enwp_key_articles"):
                publications = render_monitor(
                    {"publications": records},
                    locale,
                    report=routine,
                )
                for title in definitions[routine]["pages"].values():
                    assert (
                        publications.count(
                            f'href="{title_url(title)}"',
                        )
                        == 1
                    )
                    assert f">{title}</a>" in publications
                assert "<small" not in publications.split("</table>")[0]

    @staticmethod
    def test_fallbacks_and_aliases_in_all_locales() -> None:
        """Verify localized titles and assessment aliases."""
        for value, code in (
            (None, None),
            ("未评", "Unassessed"),
            ("未知", "Unknown"),
            ("new grade", None),
        ):
            assert assessment_code(value, "class") == code
        assert assessment_code("未評", "class") == "Unassessed"
        assert assessment_code("未知", "importance") == "Unknown"
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            card = _Page(locale).article({
                "title": "源条目",
                "url": "https://zh.wikipedia.org/wiki/Test",
                "assessment_class": "new grade",
                "assessment_importance": "未知",
            })
            expected_title = "源條目" if locale == "zh-hant" else "源条目"
            assert expected_title in str(card["link"])
            assert 'href="https://zh.wikipedia.org/wiki/Test"' in card["link"]
            assert "assessments" not in card
            assert card["title_language"] == (
                "zh" if locale == "en" else interface.language_tag
            )
            output = render_dashboard(None, None, None, locale)
            assert interface.text("nav.skip") in output
            assert 'class="assessment-guide"' not in output
