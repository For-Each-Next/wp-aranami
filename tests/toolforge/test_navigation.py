"""Verify localized native navigation and current-page links."""

from __future__ import annotations

import re
import unittest

from webservice.pages import render_about, render_monitor


def _navigation(locale: str, path: str) -> str:
    """Render the shared header for one route and interface language.

    Returns:
        The global navigation markup without the unrelated footer.
    """
    rendered = render_about(
        None,
        locale,
        navigation={"path": path, "languages": []},
    )
    match = re.search(
        r'<nav class="global-navigation"[^>]*>(.*?)</nav>',
        rendered,
        flags=re.DOTALL,
    )
    assert match is not None
    return match[1]


class NavigationTests(unittest.TestCase):
    """Keep the tools disclosure usable as ordinary HTML."""

    def test_tools_links_live_in_localized_native_disclosure(
        self,
    ) -> None:
        """Keep newsletter and checks in Tools."""
        for locale, tools, newsletter, logs in (
            ("en", "Tools", "Newsletter drafts", "Run logs"),
            ("zh-hans", "工具", "简讯草稿", "运行日志"),
            ("zh-hant", "工具", "簡訊草稿", "執行日誌"),
        ):
            with self.subTest(locale=locale):
                navigation = _navigation(locale, "/")
                details = re.search(
                    r'<details class="navigation-tools">(.*?)</details>',
                    navigation,
                    flags=re.DOTALL,
                )
                assert details is not None
                assert f"<summary>{tools}</summary>" in details[1]
                assert f'<a href="/newsletter/">{newsletter}</a>' in details[1]
                assert 'href="/logs/"' not in navigation
                assert 'href="/schedule/"' not in navigation
                about = render_about(None, locale)
                assert 'href="/logs/"' not in about
                assert logs not in about
                direct = navigation[: details.start()]
                article_menu = re.search(
                    r'<details class="navigation-tools article-list-menu">'
                    r".*?</details>",
                    direct,
                    flags=re.DOTALL,
                )
                assert article_menu is not None
                assert 'href="/quality-history/"' in article_menu[0]
                direct = direct.replace(article_menu[0], "")
                assert re.findall(r'<a href="([^"]+)"', direct) == [
                    "/",
                    "/discussions/",
                    "/article-list/",
                ]
                assert 'href="/checks/"' in details[1]
                assert 'href="/reports/"' not in details[1]
                assert 'href="/monitor/"' not in details[1]
                assert 'href="/discussions/"' not in details[1]
                assert 'href="/article-list/"' not in details[1]
                assert navigation.count('href="/newsletter/"') == 1
                assert 'role="menu' not in navigation
                assert "aria-expanded" not in navigation

    def test_current_page_remains_on_its_destination_link(self) -> None:
        """Keep the current-page marker on its destination link."""
        for locale in ("en", "zh-hans", "zh-hant"):
            for path in (
                "/",
                "/monitor/",
                "/discussions/",
                "/article-list/",
                "/quality-history/",
                "/about/",
                "/newsletter/",
            ):
                with self.subTest(locale=locale, path=path):
                    navigation = _navigation(locale, path)
                    assert re.findall(
                        r'<a href="([^"]+)" aria-current="page">',
                        navigation,
                    ) == ([] if path in {"/about/", "/monitor/"} else [path])

    @staticmethod
    def test_footer_includes_the_localized_monitor_link() -> None:
        """Link the monitor from the footer in every locale."""
        for locale, project, monitor in (
            ("en", "Video games WikiProject", "Operational status"),
            ("zh-hans", "电子游戏专题", "运行状态"),
            ("zh-hant", "電子遊戲專題", "運作狀態"),
        ):
            output = render_about(None, locale)
            footer = output.split("<footer>", 1)[1]
            assert 'href="/about/"' in footer
            assert f'<a href="/monitor/">{monitor}</a>' in footer
            assert 'href="/logs/"' not in footer
            assert f">{project}</a>" in footer
            assert 'href="/logs/"' not in output.split("<footer>", 1)[0]

    @staticmethod
    def test_section_targets_remain_stable_across_locales() -> None:
        """Keep fixed IDs and localized clipboard labels."""
        identifiers = []
        for locale in ("en", "zh-hans", "zh-hant"):
            about = render_about(None, locale)
            output = render_monitor(
                None,
                locale,
                navigation={"path": "/monitor/", "languages": []},
            )
            identifiers.append(re.findall(r'<h[23] id="([a-z0-9-]+)"', output))
            for attribute in (
                "data-heading-copy-label",
                "data-heading-copy-success",
                "data-heading-copy-failure",
                "data-heading-permalink-label",
            ):
                assert attribute + '="' in output
            assert 'href="#server-status-heading"' in output
            assert 'href="#credits"' in about
            assert 'href="#server-status-heading"' not in about
            assert 'href="/monitor/" aria-current="page"' in output
        assert identifiers[0] == identifiers[1] == identifiers[2]


if __name__ == "__main__":
    unittest.main()
