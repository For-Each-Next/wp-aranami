"""Verify revision-pinned rendered comments without network requests."""

# Exact protocol parameters and bounds are regression contracts.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion, ambiguous-unicode-character-string]

from unittest import TestCase
from unittest.mock import Mock, patch

from shared.review_sources import DISCUSSION_VARIANTS
from shared.sources.discussions import (
    convert_discussion_texts,
    fallback_discussion_text,
    read_comments,
)
from shared.support.activity import activity_observer


def _comment(html: str, *, identifier: str = "c-opening") -> dict:
    """Build one detached rendered-comment API record.

    Returns:
        HTML and exact comment identity, author and UTC signature time.
    """
    return {
        "id": identifier,
        "type": "comment",
        "author": "MintCandy",
        "timestamp": "2026-10-28T17:47:00Z",
        "html": html,
    }


class TestRenderedComments(TestCase):
    """Keep display text tied to its requested source revision."""

    def setUp(self) -> None:
        """Create a read-only source with detached response fixtures."""
        self.site = Mock()
        self.site.dbName.return_value = "zhwiki"
        self.payload = {"discussiontoolspageinfo": {"threaditemshtml": []}}
        self.site.simple_request.return_value.submit.side_effect = lambda: (
            self.payload
        )

    def comments(self, *items: dict) -> tuple:
        """Read detached thread items through the normal adapter.

        Returns:
            Typed rendered bodies at the selected immutable oldid.
        """
        self.payload["discussiontoolspageinfo"]["threaditemshtml"] = [
            {"id": "h-topic", "replies": list(items)},
        ]
        return read_comments(self.site, 123)

    def test_named_external_links_and_expanded_templates_keep_visible_text(
        self,
    ) -> None:
        """Preserve rendered labels, expanded templates and entities."""
        rows = self.comments(
            _comment(
                '<p>可使用<a rel="mw:ExtLink" href="https://example.test/">'
                '輔助工具</a>，並參考<span typeof="mw:Transclusion">'
                "<b>已展開模板</b></span>。&lt;文字&gt; &amp; 其他內容。</p>",
            ),
        )
        assert (
            rows[0].text
            == "可使用輔助工具，並參考已展開模板。<文字> & 其他內容。"
        )
        assert "[" not in rows[0].text
        assert "https://" not in rows[0].text
        assert rows[0].revision_id == 123
        assert rows[0].comment_id == "c-opening"
        assert rows[0].timestamp == "2026-10-28T17:47:00+00:00"

    def test_autonumbered_external_links_have_comment_local_labels(
        self,
    ) -> None:
        """Keep rendered names and supply CSS numbers in parentheses."""
        named = (
            '<a rel="mw:ExtLink" class="external text" '
            'href="//example.test/first"><b>例子</b></a>'
        )
        number = (
            '<a rel="mw:ExtLink nofollow" href="https://example.test/link" '
            'class="external autonumber"></a>'
        )
        # Talk:中華人民共和國電子遊戲審查制度, revision 96016701.
        rows = self.comments(
            _comment(
                f"<p>遊戲發行方（{named}）。</p>"
                f"<p>以《黑神話·悟空》舉例（{number}），"
                f"不參與遊戲收益分成（{number}）。</p>"
            ),
            _comment(f"另見（{number}）。", identifier="c-reply"),
        )
        assert {row.comment_id: row.text for row in rows} == {
            "c-opening": (
                "遊戲發行方（例子）。 以《黑神話·悟空》舉例（[1]），"
                "不參與遊戲收益分成（[2]）。"
            ),
            "c-reply": "另見（[1]）。",
        }

    def test_only_visible_autonumber_anchors_use_a_number(self) -> None:
        """Ignore hidden links, preserving existing text and numbers."""
        link = '<a class="autonumber external" href="//example.test">'
        (row,) = self.comments(
            _comment(
                f"<span hidden>{link}</a></span>"
                f'<sup class="reference">{link}</a></sup>'
                '<a class="external autonumber" hidden></a>'
                '<a class="external text" title="hidden label"></a>'
                '<a class="external free">example.test</a>'
                f"（{link} </a>）{link}[23]</a>{link}標題</a>"
            )
        )
        assert row.text == "example.test（[1]）[23]標題"

    def test_media_hidden_elements_and_references_are_not_body_prose(
        self,
    ) -> None:
        """Omit rendered images, hidden content and UI references."""
        rows = self.comments(
            _comment(
                '<p>Visible<img alt="Internet-group-chat.svg|48px" '
                'src="x"> text.'
                '<figure><img src="x"><figcaption>Media caption</figcaption>'
                "</figure>"
                "<span hidden>hidden</span>"
                '<span aria-hidden="true">hidden</span>'
                '<span style="display: none !important">hidden</span>'
                '<span style="visibility:hidden">hidden</span>'
                '<sup class="reference">[1]</sup><script>untrusted()</script>'
                "<style>.hidden{}</style>"
                '<span typeof="mw:File">image label</span>'
                "</p><p>Second paragraph.</p>",
            ),
        )
        assert rows[0].text == "Visible text. Second paragraph."

    def test_rename_request_recovers_empty_parsoid_language_blocks(
        self,
    ) -> None:
        """Keep the two company names and a Ping in the opening text."""
        rows = self.comments(
            _comment(
                '<p>“<span typeof="mw:LanguageVariant" '
                'data-mw-variant=\'{"disabled":{"t":"光聚晶電聯合"}}\'>'
                '</span>”→“<span typeof="mw:LanguageVariant" '
                'data-mw-variant=\'{"disabled":{"t":"大宇&lt;b&gt;資訊'
                "&lt;/b&gt;\"}}'></span>”：如@"
                '<a href="./User:Nostalgiacn"></a>所说，当前条目…</p>',
            )
        )
        assert rows[0].text == (
            "“-{光聚晶電聯合}-”→“-{大宇資訊}-”：如@Nostalgiacn所说，当前条目…"
        )
        assert fallback_discussion_text(rows[0].text) == (
            "“光聚晶電聯合”→“大宇資訊”：如@Nostalgiacn所说，当前条目…"
        )

    def test_ping_metadata_only_replaces_missing_visible_names(self) -> None:
        """Preserve link labels and ignore arbitrary template text."""
        template = (
            '<span typeof="mw:Transclusion" data-mw=\'{"parts":['
            '{"template":{"target":{"wt":"Ping"},"params":'
            '{"1":{"wt":"Sim_Chi_Yun"},"label":{"wt":"NOT A USER"}}}}]}\'>'
        )
        rows = self.comments(
            _comment(
                template
                + "@：</span>你好，你的圖片的Steam版横圖片有點文字太小。"
                + template
                + '@<a href="./User:Sim_Chi_Yun">阿雲</a>：</span>收到。'
                + template.replace("Ping", "Other")
                + "正文</span>"
            ),
        )
        assert rows[0].text == (
            "@Sim Chi Yun：你好，你的圖片的Steam版横圖片有點文字太小。"
            "@阿雲：收到。正文"
        )

    def test_ping_recovers_empty_and_nested_placeholder_user_links(
        self,
    ) -> None:
        """Keep one mention, punctuation and the untouched body."""
        template = (
            '<span typeof="mw:Transclusion" data-mw=\'{"parts":['
            '{"template":{"target":{"wt":"ping"},"params":'
            '{"1":{"wt":"Nostalgiacn"}}}}]}\'>'
        )
        for ping in (
            '@<a href="./User:Nostalgiacn"></a>：',
            (
                '@<a href="./User:Nostalgiacn?action=edit&amp;redlink=1">'
                '<span typeof="mw:LanguageVariant"></span></a>：'
            ),
            (
                '@<a href="/w/index.php?title=User:Nostalgiacn" '
                'title="User:Nostalgiacn"></a>：'
            ),
            '<a title="User:Nostalgiacn">@：</a>',
            template + "@：</span>",
            template + '@<a><span typeof="mw:Placeholder"/></a>：</span>',
            template + '@<a href="./User:Nostalgiacn"></a>：</span>',
            "@" + template + "</span>：",
        ):
            with self.subTest(ping=ping):
                rows = self.comments(_comment(ping + "你好，你的圖片…"))
                assert rows[0].text == "@Nostalgiacn：你好，你的圖片…"

    def test_damaged_body_and_default_label_omit_controls(self) -> None:
        """Keep malformed text printable even if conversion fails."""
        raw = "甲\x00乙\x7f-{丙"
        rows = self.comments(_comment("<p>" + raw + "</p>"))
        assert rows[0].text == "甲 乙 -{丙"
        assert fallback_discussion_text(raw) == "甲 乙 丙"

    def test_regional_rules_and_chinese_usernames_retain_choices(
        self,
    ) -> None:
        """Keep localized choices without leaking hidden content."""
        for key in ("bidir", "twoway"):
            with self.subTest(key=key):
                rows = self.comments(
                    _comment(
                        '<p>@<a href="/wiki/使用者:齊天大聖">齊天大聖</a>：'
                        f'<span data-mw-variant=\'{{"{key}":['
                        '{"l":"zh-cn","t":"软件"},'
                        '{"l":"zh-tw","t":{"_h":"軟體"}}]}\'>软件</span>'
                        '<meta data-mw-variant=\'{"disabled":{"t":"hide"}}\'>'
                        '<span hidden data-mw-variant=\'{"disabled":'
                        '{"t":"hidden"}}\'></span>'
                        '<span data-mw-variant="invalid">正文</span></p>'
                    )
                )
                assert rows[0].text == (
                    "@-{齊天大聖}-：-{zh-cn:软件;zh-tw:軟體;}-正文"
                )
                assert fallback_discussion_text(rows[0].text) == (
                    "@齊天大聖：软件正文"
                )

    def test_filtered_choices_do_not_replace_short_user_labels(self) -> None:
        """Keep filtered conversion and custom visible link text."""
        rows = self.comments(
            _comment(
                '<p>@<a href="./User:abcde">c</a>：'
                '<span data-mw-variant=\'{"filter":{"l":["zh","zh-hans",'
                '"zh-hant"],"t":"電腦"}}\'></span></p>'
            )
        )
        assert rows[0].text == "@c：-{zh;zh-hans;zh-hant|電腦}-"
        assert fallback_discussion_text(rows[0].text) == "@c：電腦"

    def test_mathml_uses_visible_math_without_source_annotations(self) -> None:
        """Preserve visible formula text without raw TeX metadata."""
        rows = self.comments(
            _comment(
                "<p>Formula <math><semantics><mi>x</mi>"
                '<annotation encoding="application/x-tex">'
                r"{\displaystyle x}</annotation>"
                '<annotation-xml encoding="MathML-Content">'
                "<ci>duplicate</ci></annotation-xml>"
                "</semantics></math> follows.</p>",
            ),
        )
        assert rows[0].text == "Formula x follows."

    def test_opening_and_later_replies_remain_separate(self) -> None:
        """Never concatenate another comment into the opening body."""
        first = _comment("<p>Opening only.</p>")
        first["replies"] = [
            _comment(
                "<p>Later reply.</p>",
                identifier="c-reply",
            ),
        ]
        rows = self.comments(first)
        assert {row.comment_id: row.text for row in rows} == {
            "c-opening": "Opening only.",
            "c-reply": "Later reply.",
        }

    def test_request_is_pinned_and_observability_names_rendered_comments(
        self,
    ) -> None:
        """Request signature-free HTML only at the selected oldid."""
        observed = []
        with activity_observer(
            lambda kind, source: observed.append((kind, source)),
        ):
            self.comments(_comment("<p>Body.</p>"))
        self.site.simple_request.assert_called_once_with(
            action="discussiontoolspageinfo",
            oldid=123,
            prop="threaditemshtml",
            threaditemsflags="excludesignatures",
            formatversion=2,
        )
        assert observed[0][1]["dataset"] == "discussion_comments"
        assert observed[0][1]["references"] == [
            {"kind": "revision", "value": "123"},
        ]

    def test_repeated_subheadings_keep_one_comment_each(self) -> None:
        """Collapse roots repeating nested subheading comments."""
        opening = _comment("<p>Opening only.</p>")
        reply = _comment("<p>Later reply.</p>", identifier="c-reply")
        subheading = {"id": "h-subtopic", "replies": [reply]}
        opening["replies"] = [subheading]
        self.payload["discussiontoolspageinfo"]["threaditemshtml"] = [
            {"id": "h-topic", "replies": [opening]},
            subheading,
        ]
        rows = read_comments(self.site, 123)
        assert len(rows) == 2
        assert {row.comment_id: row.text for row in rows} == {
            "c-opening": "Opening only.",
            "c-reply": "Later reply.",
        }

    def test_conflicting_ids_leave_only_affected_comments_unknown(
        self,
    ) -> None:
        """Omit conflicting IDs while retaining other comments."""
        rows = self.comments(
            _comment("<p>One.</p>"),
            _comment("<p>Different.</p>"),
            _comment("<p>One.</p>"),
            _comment("<p>Independent.</p>", identifier="c-independent"),
        )
        assert len(rows) == 1
        assert rows[0].comment_id == "c-independent"
        assert rows[0].text == "Independent."

    def test_refused_or_mismatched_revisions_never_fall_back(self) -> None:
        """Reject errors and conflicting revision provenance."""
        for payload in (
            {"error": {"code": "nosuchrevid"}},
            {"discussiontoolspageinfo": {"revid": 124, "threaditemshtml": []}},
            {"oldid": 124, "discussiontoolspageinfo": {"threaditemshtml": []}},
        ):
            self.payload = payload
            self.site.simple_request.reset_mock()
            with self.assertRaises(ValueError):
                read_comments(self.site, 123)
            assert self.site.simple_request.call_count == 1

    def test_invalid_ids_and_bounded_html_fail_before_acceptance(self) -> None:
        """Reject unsafe revision IDs and oversized rendered bodies."""
        for revision in (None, True, 0, -1, "123"):
            with self.assertRaises(ValueError):
                read_comments(self.site, revision)
        self.site.simple_request.assert_not_called()
        with (
            patch("shared.sources.discussions._MAX_HTML_BYTES", 5),
            self.assertRaises(ValueError),
        ):
            self.comments(_comment("<p>Too long.</p>"))

    def test_empty_rendered_thread_is_explicit_empty(self) -> None:
        """Keep valid empty coverage distinct from a failed read."""
        assert read_comments(self.site, 123) == ()


class TestDiscussionConversion(TestCase):
    """Test bounded parse batches independently of the source client."""

    def setUp(self) -> None:
        """Give every batch a fresh detached source client."""
        self.site = Mock()
        self.site.dbName.return_value = "zhwiki"
        self.submit = self.site.simple_request.return_value.submit

    def test_convert_paired_text_in_identity_order_for_seven_variants(
        self,
    ) -> None:
        """Restore reversed labels by their original positions."""
        title = "建議更名：“-{光聚晶電聯合}-”→“-{大宇資訊}-”"
        body = "@Nostalgiacn：-{zh-cn:软件;zh-tw:軟體;}-"
        assert set(DISCUSSION_VARIANTS) == {
            "zh",
            "zh-cn",
            "zh-tw",
            "zh-hk",
            "zh-mo",
            "zh-sg",
            "zh-my",
        }
        for variant in DISCUSSION_VARIANTS:
            expected = "軟體" if variant == "zh-tw" else "软件"
            self.submit.return_value = {
                "parse": {
                    "text": (
                        '<div><span id="aranami-discussion-1">'
                        f"@Nostalgiacn：{expected} &amp; Steam</span>"
                        '<span id="aranami-discussion-0">'
                        "建議更名：“光聚晶電聯合”→“大宇資訊”</span></div>"
                    )
                }
            }
            result = convert_discussion_texts(
                self.site, (title, body + " & Steam"), variant=variant
            )
            assert result == (
                "建議更名：“光聚晶電聯合”→“大宇資訊”",
                f"@Nostalgiacn：{expected} & Steam",
            )
            request = self.site.simple_request.call_args.kwargs
            assert request["variant"] == variant
            assert request["action"] == "parse"
            assert request["parser"] == "legacy"
            assert request["prop"] == "text"
            assert "-{R|光聚晶電聯合}-" in request["text"]
            assert "-{zh-cn:软件;zh-tw:軟體;}-" in request["text"]
            assert request["text"].count('<span id="aranami-discussion-') == 2
        assert self.submit.call_count == 7

    def test_rendered_text_cannot_add_wiki_actions_or_page_rules(
        self,
    ) -> None:
        """Keep templates, links and user-supplied HTML inert."""
        self.submit.return_value = {
            "parse": {"text": '<span id="aranami-discussion-0">纯文本</span>'}
        }
        body = (
            '{{Ping|用户}}[[link]]<span id="aranami-discussion-2">~~~~'
            "__NOEDITSECTION__"
            "-{H|隐藏=>zh-cn:覆盖;}-"
            "-{A|zh-cn:转换;zh-tw:轉換;}-"
        )
        convert_discussion_texts(self.site, (body,), variant="zh-cn")
        text = self.site.simple_request.call_args.kwargs["text"]
        assert "{{" not in text
        assert "[[" not in text
        assert "~~~~" not in text
        assert "__NOEDITSECTION__" not in text
        assert "&#95;&#95;NOEDITSECTION&#95;&#95;" in text
        assert "-{H|" not in text
        assert "-{A|" not in text
        assert "-{zh-cn:转换;zh-tw:轉換;}-" in text
        assert text.count("<span") == 1
        assert "Ping&#124;用户" in text
        assert not fallback_discussion_text("-{H|隐藏=>zh-cn:覆盖;}-")

    def test_reject_invalid_or_partial_batches(self) -> None:
        """Reject mismatched or incomplete labels before caching."""
        for texts, variant in (
            ((), "zh"),
            (("x",) * 51, "zh"),
            (("无效",), "en"),
            ((" ",), "zh"),
            (("x\n",), "zh"),
            (("x" * 4097,), "zh"),
        ):
            with self.assertRaises(ValueError):
                convert_discussion_texts(self.site, texts, variant=variant)
        self.site.simple_request.assert_not_called()
        marker = '<span id="aranami-discussion-0">'
        for html in (
            None,
            "",
            marker + "</span>",
            marker + "control\x7f</span>",
            marker + "label",
            marker + "<b>bold</b></span>",
            (marker + "A</span>") * 2,
            marker.replace("0", "1") + "unexpected</span>",
        ):
            self.submit.return_value = {"parse": {"text": html}}
            with self.subTest(html=html), self.assertRaises(ValueError):
                convert_discussion_texts(self.site, ("text",), variant="zh")
        with (
            patch("shared.sources.language_conversion._MAX_HTML", 8),
            self.assertRaises(ValueError),
        ):
            self.submit.return_value = {"parse": {"text": marker + "A</span>"}}
            convert_discussion_texts(self.site, ("text",), variant="zh")
