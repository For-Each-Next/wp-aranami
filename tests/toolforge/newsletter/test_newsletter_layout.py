"""Verify newsletter layouts preserve their original wiki design.

The fixture reproduces Chinese Wikipedia revision 94691317 under
CC BY-SA 4.0. Source and contributor history are available at
https://zh.wikipedia.org/w/index.php?oldid=94691317.
"""

# Literal source counts and authored Chinese punctuation are fixtures.
# ruff: file-ignore[magic-value-comparison, ambiguous-unicode-character-string]

from __future__ import annotations

import copy
import datetime as dt
import re
import unittest
from pathlib import Path
from unittest.mock import Mock

from pywikibot.exceptions import NoPageError

from data.newsletter.layout import DELTA_OPEN, valid_main_layout
from shared.newsletter import ROOT, Issue
from tasks.zhwiki.newsletter.collection import collect_source_facts
from tasks.zhwiki.newsletter.layout import prepare_main_layout
from updater.services.newsletter import render_issue
from updater.services.newsletter_layout import main_page_styles

_FIXTURE = (
    Path(__file__).parents[2] / "fixtures/newsletter-main-2026-10.wikitext"
)
_SOURCE_ISSUE = Issue.parse("2026-10")


def _original() -> str:
    """Return the verified October 2026 main-page source."""
    return _FIXTURE.read_text(encoding="utf-8")


def _restore(layout: dict, issue: Issue = _SOURCE_ISSUE) -> str:
    """Fill source slots with known original values for comparison.

    Returns:
        The original source with its issue navigation intact.
    """
    values = {
        "issue": issue.value,
        "previous_issue": issue.previous,
        "next_issue": issue.next,
        "publication_date": f"{issue.year}年{issue.month}月",
        "quarter": issue.quarter_label,
        "number": "廿八" if issue == _SOURCE_ISSUE else "廿七",
        "overview_asof": f"截至{issue.quarter_label}底",
    }
    for key, count in layout["baseline_counts"].items():
        values[f"count:{key}"] = f"{count:,}"
        difference = {"total": 216, "ga": 1, "dyk": 21}.get(key)
        values[f"delta:{key}"] = (
            f"{layout['delta_open']}（+{difference}）{layout['delta_close']}"
            if difference is not None
            else ""
        )
    return re.sub(
        r"@@aranami:([a-z_:]+)@@",
        lambda match: values[match[1]],
        layout["text"],
    )


class SourceReader:
    """Supply actual layouts and synthetic numeric sources."""

    @staticmethod
    def prime(_titles: list[str]) -> None:
        """Keep the synthetic current pages ready for one pass."""

    @staticmethod
    def prime_history(_windows: object) -> None:
        """Keep the synthetic historical pages ready for one pass."""

    @staticmethod
    def resolve(title: str) -> str:
        """Return the unchanged canonical fixture title."""
        return title

    @staticmethod
    def resolve_many(_titles: list[str]) -> None:
        """Accept a batched fixture title-resolution request."""

    @staticmethod
    def resolve_page_id(_title: str) -> int | None:
        """Leave fixture page identities unknown.

        Returns:
            None because no page-ID fixture was supplied.
        """
        return None

    @staticmethod
    def history(title: str, _start: dt.date, _end: dt.date) -> list[dict]:
        """Report missing monthly publication evidence.

        Raises:
            NoPageError: No historical publication fixture was supplied.
        """
        page = Mock()
        page.title.return_value = title
        raise NoPageError(page)

    def __init__(self, originals: dict[str, str]) -> None:
        """Retain source pages and their revision provenance."""
        self.originals = {
            "Module:PJ:VG/NL/data": (
                'return {{id="2026-10",date={2026,10,nil}}}'
            ),
            **originals,
        }
        self.sources = {}
        self.reads = []

    def __call__(self, title: str) -> str:
        """Read a source with normal missing-page semantics.

        Returns:
            The retained source text.

        Raises:
            NoPageError: A source page is absent.
        """
        self.reads.append(title)
        if title not in self.originals:
            page = Mock()
            page.title.return_value = title
            raise NoPageError(page)
        self.sources[title] = {
            "label": title,
            "url": "https://zh.wikipedia.org/w/index.php?oldid=94691317",
        }
        return self.originals[title]

    @staticmethod
    def at(_title: str, _before: dt.datetime) -> str:
        """Return a literal count without daily totals."""
        return "<section begin=count/>7<section end=count/>"


class NewsletterSourceLayoutTests(unittest.TestCase):
    """Keep source markup and metadata boundaries intact."""

    @staticmethod
    def test_original_markup_round_trips() -> None:
        """Preserve the exact source outside explicitly managed data."""
        original = _original()
        layout = prepare_main_layout(original, _SOURCE_ISSUE)
        assert layout is not None
        assert _restore(layout) == original
        assert layout["number_style"] == "chinese"
        assert layout["baseline_counts"] == {
            "total": 13016,
            "fa": 25,
            "fl": 11,
            "ga": 216,
            "dyk": 1470,
            "bplus": 7,
            "topics": 3,
        }
        assert layout["delta_open"] == '<small style="color: grey;">'
        assert "skin-invert-image" in layout["text"]
        assert "|典範條目]]" in layout["text"]
        assert "#典范条目" in layout["text"]

    @staticmethod
    def test_updated_issue_can_supply_the_next_layout() -> None:
        """Reuse span deltas and migrate the original masthead once."""
        source = (
            _original()
            .replace('<small style="color: grey;">', DELTA_OPEN)
            .replace("</small>", "</span>")
        )
        updated = main_page_styles(source)
        assert 'class="skin-invert"' in updated
        assert "background-color: #ccf7e6;" in updated
        assert "skin-invert-image" in updated
        assert "width: 100%; max-width: 750px" in updated
        assert "padding: min(1em, 7%);" in updated
        assert main_page_styles(updated) == updated
        layout = prepare_main_layout(updated, _SOURCE_ISSUE)
        assert layout is not None
        assert layout["delta_open"] == DELTA_OPEN
        assert layout["delta_close"] == "</span>"
        assert _restore(layout) == updated
        assert not valid_main_layout({**layout, "delta_close": "</small>"})

    @staticmethod
    def test_restore_only_the_generated_translucent_masthead() -> None:
        """Keep the old palette without replacing an editor's colors."""
        expected = main_page_styles(_original())
        start = expected.index('<div style="position: relative; overflow:')
        end = expected.index("display: flex;", start)
        previous = (
            expected[:start]
            + '<div style="background-color: rgba(60, 204, 162, 0.06); '
            'color: inherit;">\n<div style="' + expected[end:]
        )
        assert main_page_styles(previous) == expected
        custom = previous.replace("rgba(60, 204, 162, 0.06)", "#d4f0e2")
        assert main_page_styles(custom) == custom

    @staticmethod
    def test_missing_authored_links_are_restored_in_contents() -> None:
        """Restore both links while retaining the source design."""
        original = _original()
        reduced = re.sub(
            r"^\* \[\[[^\r\n]*/(?:專題|訪談)\|[^\r\n]*\]\]\n?",
            "",
            original,
            flags=re.MULTILINE,
        )
        layout = prepare_main_layout(reduced, _SOURCE_ISSUE)
        assert layout is not None
        assert _restore(layout) == original

    @staticmethod
    def test_existing_authored_labels_are_preserved() -> None:
        """Keep editor-provided section names exactly as written."""
        original = (
            _original()
            .replace(
                "專題報導：<待定>",
                "專題報導：電子遊戲保存",
            )
            .replace("訪談：<待定>", "訪談：專題成員")
        )
        layout = prepare_main_layout(original, _SOURCE_ISSUE)
        assert layout is not None
        assert _restore(layout) == original

    @staticmethod
    def test_unknown_or_incomplete_layout_is_not_redesigned() -> None:
        """Reject plain replacements and missing source metadata."""
        for text in (
            "= 電子遊戲專題簡訊 =\n* 1篇條目",
            _original().replace("第廿八號", ""),
            _original().replace("|典範條目", "|Unknown"),
            _original() + "@@aranami:unknown@@",
            _original().replace(">本期內容</div>", ">未知內容</div>"),
        ):
            assert prepare_main_layout(text, _SOURCE_ISSUE) is None

    @staticmethod
    def test_prepared_layout_validation_rejects_corruption() -> None:
        """Bound slots, source identities, count values, and markup."""
        original = prepare_main_layout(_original(), _SOURCE_ISSUE)
        assert original is not None
        for key, value in (
            ("source_issue", "2026-08"),
            ("number_style", {}),
            ("delta_open", "<script>"),
            ("delta_close", "</small><script>"),
            ("text", original["text"] + "@@aranami:unknown!@@"),
            ("baseline_counts", {"total": True}),
        ):
            malformed = copy.deepcopy(original)
            malformed[key] = value
            assert not valid_main_layout(malformed), key
        assert valid_main_layout(None)

    @staticmethod
    def test_saved_two_link_layout_remains_readable_until_refresh() -> None:
        """Keep older dashboard snapshots valid while refresh is due."""
        layout = prepare_main_layout(_original(), _SOURCE_ISSUE)
        assert layout is not None
        layout["text"] = re.sub(
            r"^\* \[\[[^\r\n]*/(?:專題|訪談)\|[^\r\n]*\]\]\n?",
            "",
            layout["text"],
            flags=re.MULTILINE,
        )
        assert "/專題|" not in layout["text"]
        assert "/訪談|" not in layout["text"]
        assert valid_main_layout(layout)

    @staticmethod
    def test_collector_never_uses_prior_text_for_baseline() -> None:
        """Keep missing metadata unknown despite prior text."""
        reader = SourceReader({f"{ROOT}/2026-10": _original()})
        facts = collect_source_facts(
            reader,
            now=dt.datetime(2026, 10, 31, tzinfo=dt.UTC),
            current_counts={"total": 13062},
            overview_at=lambda boundary: (
                {"fa": 7},
                f"{boundary}T00:00:00+00:00",
            ),
        )["issues"]["2027-01"]
        assert facts["main_layout"]["source_issue"] == "2026-10"
        assert facts["previous_overview"]["total"] is None
        assert facts["previous_overview"]["fa"] == 7
        assert facts["previous_overview"]["dyk"] is None
        assert any(
            source["label"] == f"{ROOT}/2026-10" for source in facts["sources"]
        )
        assert "/專題|專題報導：<待定>]]" in facts["main_layout"]["text"]
        assert "/訪談|訪談：<待定>]]" in facts["main_layout"]["text"]
        assert not any(
            title.endswith(("/專題", "/訪談")) for title in reader.reads
        )

    @staticmethod
    def test_overview_uses_all_seven_counts_and_register_deltas() -> None:
        """Render all overview rows from dated project sources."""
        reader = SourceReader({f"{ROOT}/2026-10": _original()})
        start = dt.datetime(2026, 10, 1, tzinfo=dt.UTC)
        now = dt.datetime(2026, 11, 30, tzinfo=dt.UTC)

        def at(title: str, boundary: dt.datetime) -> str:
            """Return a register fixture at the selected cutoff."""
            if title.endswith("/新条目推荐"):
                if boundary <= start:
                    return (
                        '<!-- update start="dyk" -->共計1,470篇條目'
                        '<!-- old chart data -->\n<!-- update end="dyk" -->'
                    )
                return (
                    '<!-- aranami begin="dyk" -->共計1,484篇條目\n'
                    '<!-- aranami end="dyk" -->'
                )
            if title.endswith("/话题"):
                good_topics = ["Alpha", "Beta"]
                if boundary > start:
                    good_topics.append("Gamma")
                return (
                    "=== 专题典范级话题 ===\n"
                    "{{WikiProject:电子游戏/话题/Featured}}\n"
                    "=== 专题优良级话题 ===\n"
                    + "\n".join(
                        "{{WikiProject:电子游戏/话题/" + topic + "}}"
                        for topic in good_topics
                    )
                    + "\n== 参见 ==\n"
                )
            return SourceReader.at(title, boundary)

        reader.at = Mock(side_effect=at)
        issue = Issue.parse("2027-01")
        facts = collect_source_facts(
            reader,
            now=now,
            current_counts={
                "total": 13100,
                "fa": 25,
                "fl": 11,
                "ga": 217,
                "bplus": 8,
            },
        )["issues"][issue.value]
        assert facts["overview"]["dyk"] == 1484
        assert facts["overview"]["topics"] == 3
        assert facts["previous_overview"]["dyk"] == 1470
        assert facts["previous_overview"]["topics"] == 2
        text = render_issue(issue, facts)["pages"][0]["text"]
        overview = text.split(">專題概覽</div>", 1)[1].split(
            ">本期內容</div>", 1
        )[0]
        rows = re.findall(r"^\* [\d,]+(?:篇|組)", overview, re.MULTILINE)
        assert len(rows) == 7
        assert f"|新條目推薦]]{DELTA_OPEN}（+14）</span>" in overview
        assert f"|專題優良話題]]{DELTA_OPEN}（+1）</span>" in overview
        assert (
            "font-size: 90%; color: var(--color-subtle, inherit)" in overview
        )
        assert "<small" not in overview
        assert "width: clamp" not in text
        assert text.count("background-color: #ccf7e6;") == 1
        assert "rgba(60, 204, 162" not in text

    @staticmethod
    def test_older_layout_never_supplies_an_immediate_prior_count() -> None:
        """Reuse a prior design without inventing missing baselines."""
        layout = prepare_main_layout(_original(), _SOURCE_ISSUE)
        assert layout is not None
        older = _restore(layout, Issue.parse("2026-07"))
        reader = SourceReader({f"{ROOT}/2026-07": older})
        facts = collect_source_facts(
            reader,
            now=dt.datetime(2026, 10, 31, tzinfo=dt.UTC),
            current_counts={"total": 13062},
        )["issues"]["2027-01"]
        assert facts["main_layout"]["source_issue"] == "2026-07"
        assert facts["previous_overview"]["total"] is None


if __name__ == "__main__":
    unittest.main()
