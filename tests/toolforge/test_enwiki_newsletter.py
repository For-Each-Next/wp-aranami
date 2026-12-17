"""Exercise the native archive with synthetic translations only."""

# Match the Chinese punctuation that readers see.
# ruff: file-ignore[ambiguous-unicode-character-string]

from __future__ import annotations

import json
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path

from starlette.testclient import TestClient

from data.newsletter.enwiki import ARCHIVE_PATH
from webservice.server import create_app

_ROUTE = "/newsletter-enwiki/"
_KEY = "20120304"
_ISSUE = f"{_ROUTE}{_KEY}/"
_SOURCE = (
    "https://en.wikipedia.org/wiki/"
    "Wikipedia:WikiProject_Video_games/Newsletter/"
)
_LINK = "https://example.org/search?a=b&lang=zh#Title"


def _sample() -> dict:
    """Make an independent archive for each test.

    Returns:
        One synthetic issue with two sections and an external link.
    """
    return {
        "version": 1,
        "index_revision": 1,
        "model": "Sample AI",
        "issues": [
            {
                "date": _KEY,
                "revision": 2,
                "status": "draft",
                "sections": [
                    {
                        "anchor": "feature",
                        "source": "#:~:text=Feature",
                        "revision": 2,
                        "title": ["專題：測試"],
                        "blocks": [
                            {
                                "kind": "p",
                                "lines": [["<script>", ["連結", _LINK]]],
                            }
                        ],
                    },
                    {
                        "anchor": "interview",
                        "source": "/Interview",
                        "revision": 3,
                        "title": ["訪談：", ["Reader", _LINK]],
                        "blocks": [
                            {"kind": "question", "lines": [["問？"]]},
                            {"kind": "p", "lines": [["答。"]]},
                        ],
                    },
                ],
            }
        ],
    }


class EnglishNewsletterTests(unittest.TestCase):
    """Check reader navigation and replacement of the local archive."""

    def setUp(self) -> None:
        """Create an isolated website without reports or wiki data."""
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = home / ARCHIVE_PATH
        self.path.parent.mkdir()
        self.client = TestClient(create_app(home))
        self.addCleanup(self.client.close)

    def publish(self, value: dict) -> None:
        """Replace the fixture as one complete generation."""
        staged = self.path.with_suffix(".new")
        staged.write_text(json.dumps(value), encoding="utf-8")
        staged.replace(self.path)

    def test_read_from_directory(self) -> None:
        """Link the issue, fragments, source revisions and body URLs."""
        self.publish(_sample())
        index = self.client.get(_ROUTE + "?lang=zh-hant")
        assert index.status_code == HTTPStatus.OK
        assert f'href="{_ISSUE}">2012年3月刊</a>' in index.text
        assert f'href="{_ISSUE}#feature">專題：測試</a>' in index.text
        assert f'href="{_ISSUE}#interview">訪談：Reader</a>' in index.text
        assert index.text.count('<span aria-hidden="true">—</span>') == 1
        originals = index.text.count('class="translation-source"')
        assert index.text.count('class="translation-original"') == originals
        assert f'href="{_SOURCE}{_KEY}#:~:text=Feature"' in index.text
        assert f'href="{_SOURCE}{_KEY}/Interview"' in index.text
        assert "未發表的草稿" in index.text
        assert "Sample AI" not in index.text
        response = self.client.get(_ISSUE + "?render=vue")
        assert response.status_code == HTTPStatus.OK
        body = response.text
        assert '<h2 id="feature">專題：測試</h2>' in body
        assert '<h2 id="interview">訪談：<a' in body
        assert "Sample AI" in body
        assert f'href="{_SOURCE}{_KEY}?oldid=2"' in body
        assert "Special:PermanentLink/3" in body
        assert "https://creativecommons.org/licenses/by-sa/4.0/" in body
        assert f'href="{_SOURCE}{_KEY}?action=history"' in body
        assert f'href="{_ROUTE}#issue-{_KEY}"' in body
        assert (
            '&lt;script&gt;<a href="https://example.org/search?a=b&amp;lang=zh#Title">連結</a>'
            in body
        )
        assert "<strong>問？</strong>" in body
        assert "<p>答。</p>" in body
        assert "app.js" not in body

    def test_locales_and_selection(self) -> None:
        """Keep language switching and exact native routes available."""
        self.publish(_sample())
        for locale, title, heading in (
            ("en", "March 2012", "專題：測試"),
            ("zh-hans", "2012年3月刊", "专题：测试"),
            ("zh-hant", "2012年3月刊", "專題：測試"),
        ):
            page = self.client.get(f"{_ISSUE}?lang={locale}")
            assert title in page.text
            assert f'<h2 id="feature">{heading}</h2>' in page.text
            assert f'href="{_ISSUE}?lang=zh-hans"' in page.text
            assert f'href="{_ROUTE}" aria-current="page"' in page.text
        head = self.client.head(_ISSUE)
        assert head.status_code == HTTPStatus.OK
        assert not head.content
        for path in ("no/", "20120230/", "20120305/", _KEY, "x/y/"):
            assert (
                self.client.get(_ROUTE + path).status_code
                == HTTPStatus.NOT_FOUND
            )
        assert (
            self.client.post(_ISSUE).status_code
            == HTTPStatus.METHOD_NOT_ALLOWED
        )
        assert (
            self.client.get(_ISSUE + "?a=1&b=2&c=3&d=4&e=5&f=6").status_code
            == HTTPStatus.BAD_REQUEST
        )

    def test_issue_navigation_follows_archive_order(self) -> None:
        """Link adjacent issues above and below the text."""
        archive = _sample()
        [issue] = archive["issues"]
        earlier = "20080409"
        later = "20131107"
        archive["issues"] = [
            dict(issue, date=earlier, status="published"),
            issue,
            dict(issue, date=later, status="unreleased"),
        ]
        self.publish(archive)
        menus = 2
        middle = self.client.get(f"{_ISSUE}?lang=zh-hans").text
        assert middle.count('aria-label="简讯导航"') == menus
        for link in (
            f'href="{_ROUTE}{earlier}/" rel="prev">上期</a>',
            f'href="{_ROUTE}#issue-{_KEY}">目录</a>',
            f'href="{_ROUTE}{later}/" rel="next">下期</a>',
        ):
            assert middle.count(link) == menus
        first = self.client.get(f"{_ROUTE}{earlier}/?lang=en").text
        assert 'rel="prev"' not in first
        assert first.count(f'href="{_ISSUE}" rel="next">Next</a>') == menus
        last = self.client.get(f"{_ROUTE}{later}/?lang=zh-hant").text
        assert 'rel="next"' not in last
        assert last.count(f'href="{_ROUTE}#issue-{later}">目錄</a>') == menus

    def test_replacement_and_invalid_inputs(self) -> None:
        """Reject stale, partial, unsafe or ambiguous uploads."""
        unavailable = HTTPStatus.SERVICE_UNAVAILABLE
        assert self.client.get(_ROUTE).status_code == unavailable
        self.publish(_sample())
        assert "Sample AI" in self.client.get(_ISSUE).text
        for bad in ("javascript:alert(1)", "//example.org", "https://x y/"):
            value = _sample()
            block = value["issues"][0]["sections"][0]["blocks"][0]
            block["lines"] = [[["Bad", bad]]]
            self.publish(value)
            assert self.client.get(_ISSUE).status_code == unavailable
        value = _sample()
        parts = value["issues"][0]["sections"]
        parts[1]["anchor"] = "feature"
        self.publish(value)
        assert self.client.get(_ROUTE).status_code == unavailable
        self.path.write_bytes(b"{")
        assert self.client.get(_ISSUE).status_code == unavailable
        self.publish({**_sample(), "model": "Another AI"})
        assert "Another AI" in self.client.get(_ISSUE).text
        saved = self.path.with_suffix(".saved")
        self.path.rename(saved)
        self.path.symlink_to(saved)
        assert self.client.get(_ISSUE).status_code == unavailable
