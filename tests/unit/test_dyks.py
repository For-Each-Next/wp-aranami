"""Verify DYK parsing, counts, cache reuse, and proposed edits."""

# Keep calls to internal routines available to focused offline tests.
# ruff: file-ignore[private-member-access]

from contextlib import nullcontext
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import quote

import mwparserfromhell
import polars as pl
from pywikibot.site import BaseSite, Namespace

from data.runtime import report_membership
from runtime.reporting import JobContext, dyks as dyk_job
from shared.support.dates import parse_date
from shared.support.regions import region_content
from tasks.zhwiki import dyks
from tasks.zhwiki.article_history import extract_events
from updater.edit_summary import (
    MAX_EDIT_SUMMARY_BYTES,
    EditSummary,
)
from updater.services.zhwiki import dyks as rendering

_ORIGINAL_REVISION = 101
_PUBLISHED_REVISION = 102
_BOARD_URL = "https://zh.wikipedia.org/wiki/Wikipedia:DYK_candidates"


def _board_entry(title: str, result: str | None = None) -> dict:
    """Build a retained review row for the pinned nomination board.

    Returns:
        A local fixture with an exact section link.
    """
    return {
        "title": title,
        "result": result,
        "review_url": f"{_BOARD_URL}#{quote(title, safe='')}",
    }


def _update_report(
    original: str,
    site: BaseSite,
    today: date,
    *,
    project: str,
    report_title: str,
) -> str:
    """Exercise preparation and rendering together.

    Returns:
        Complete proposed report text.
    """
    prepared = dyks.prepare_report(
        original,
        site,
        today,
        project=project,
        report_title=report_title,
    )
    return rendering.update_text(original, prepared)


def _prepared_fixture(text: str, members: dict[str, int | None]) -> Mock:
    """Provide prepared facts for publication-only fixtures.

    Returns:
        Controlled runtime metadata paired with fixture output.
    """
    return Mock(text=text, members=members, previous_members={}, result=None)


class _OfflineSite(BaseSite):
    """Provide Chinese namespace identities without network requests."""

    @staticmethod
    def _build_namespaces() -> dict[int, Namespace]:
        """Build the localized template namespace for title parsing.

        Returns:
            Built-in namespace metadata with Chinese template aliases.
        """
        namespaces = Namespace.builtin_namespaces()
        namespaces[Namespace.TEMPLATE] = Namespace(
            Namespace.TEMPLATE,
            canonical_name="Template",
            custom_name="模板",
            aliases=["模版"],
            case="first-letter",
        )
        return namespaces

    @staticmethod
    def encodings() -> tuple[str, ...]:
        """Return the supported encoding for local title parsing."""
        return ("utf-8",)

    def dbName(self) -> str:  # ruff: ignore[invalid-function-name]
        """Return the expected wiki identity without siteinfo access."""
        return f"{self.code}wiki"

    def namespace(
        self,
        number: int,
        *,
        all_ns: bool = False,
    ) -> str | Namespace:
        """Return localized namespace metadata or its canonical title.

        Args:
            number: Numeric namespace identifier.
            all_ns: Whether to return complete metadata.

        Returns:
            Namespace metadata or its localized name.
        """
        namespace = self.namespaces[number]
        return namespace if all_ns else namespace[0]


def _dates(
    text: str,
    site: BaseSite,
    history: tuple[str, ...],
    talk: tuple[str, ...],
) -> list[date | None]:
    """Return appearances from the shared historical extractor."""
    events = extract_events(text, site, history, talk)
    return sorted(
        (row["date"] for row in events if row["kind"] == "dyk"),
        key=lambda value: (value is None, value),
    )


class TestDykDates(TestCase):
    """Verify multilingual dates and template extraction."""

    @staticmethod
    def test_parses_historical_date_formats_and_rejects_missing_year() -> None:
        """Parse complete and partial dates deterministically in UTC."""
        cases = {
            "20240115123456": date(2024, 1, 15),
            "202402": date(2024, 2, 1),
            "2024": date(2024, 1, 1),
            "2024年1月1日 (一) 12:34:56": date(2024, 1, 1),
            "January 15, 2024": date(2024, 1, 15),
            "2024-01": date(2024, 1, 1),
            "@0": date(1970, 1, 1),
            "": None,
            "February 30, 2024": None,
            "January 1": None,
            "20240230": None,
        }
        assert {text: parse_date(text) for text in cases} == cases

    @staticmethod
    def test_extracts_aliases_all_history_fields_and_unknown_dates() -> None:
        """Keep repeated DYK events and dates beyond the old limit."""
        text = (
            "{{条目历史|dykdate=2020-01-01|dyk30date=2021-03-02}}"
            "{{Template:DYKtalk|date=2022年2月3日}}"
            "{{DYK_talk|2023年|4月5日}}{{DYKtalk|date=unknown}}"
            "{{Article history|dykdate=1999-01-01}}"
        )
        actual = _dates(
            text,
            _OfflineSite("zh", "wikipedia"),
            ("Template:Article history", "模板:条目历史"),
            ("Template:DYKtalk", "Template:DYK talk"),
        )
        assert actual == [
            date(1999, 1, 1),
            date(2020, 1, 1),
            date(2021, 3, 2),
            date(2022, 2, 3),
            date(2023, 4, 5),
            None,
        ]

    @staticmethod
    def test_invalid_named_date_falls_back_to_positional_components() -> None:
        """Match the verified DYKtalk named-date error fallback."""
        assert _dates(
            "{{DYKtalk|date=invalid|2024年|5月6日}}",
            _OfflineSite("zh", "wikipedia"),
            ("Article history",),
            ("DYKtalk",),
        ) == [date(2024, 5, 6)]

    @staticmethod
    def test_all_active_history_calls_contribute_dyk_dates() -> None:
        """Read active aliases and ignore blank slots and quotes."""
        actual = _dates(
            "{{Article history|dykdate=2020-01-01}}"
            "{{ArticleHistory|dykdate=2021-01-01|dyk2date=|dyk2entry=PRNo}}"
            "<blockquote>{{Article history|dykdate=2030-01-01}}</blockquote>",
            _OfflineSite("zh", "wikipedia"),
            ("Template:Article history", "Template:ArticleHistory"),
            (),
        )
        assert actual == [date(2020, 1, 1), date(2021, 1, 1)]

    def test_chinese_extractor_rejects_the_english_wiki(self) -> None:
        """Keep English and Chinese template semantics separate."""
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            _dates(
                "{{Article history|dykdate=2024-01-01}}",
                _OfflineSite("en", "wikipedia"),
                ("Article history",),
                ("DYKtalk",),
            )


class TestDykReports(TestCase):
    """Verify report grouping and first-appearance counts."""

    @staticmethod
    def test_statistics_count_first_valid_event_once_per_article() -> None:
        """Ignore unknown dates and count articles at their debut."""
        frame = pl.DataFrame(
            {
                "dyk_dates": [
                    [date(2024, 4, 2), date(2024, 1, 3)],
                    [date(2024, 3, 31), None],
                    [None],
                ],
            },
        )
        assert dyks.build_statistics(frame, date(2024, 5, 20)) == (
            ("2023-12-31", 0),
            ("2024-03-31", 2),
            ("2024-05-20", 2),
        )
        assert dyks.build_statistics(frame, date(2024, 3, 31)) == (
            ("2023-12-31", 0),
            ("2024-03-31", 2),
        )

    @staticmethod
    def test_visible_report_uses_latest_date_without_json_comment() -> None:
        """List repeat DYKs by latest year and count their debut."""
        completed = pl.DataFrame(
            {
                "title": ["游戏甲", "游戏乙", "游戏丙"],
                "class": ["优良", "初级", "初级"],
                "importance": ["高", "低", "低"],
                "page_id": [1, 2, 3],
                "dyk_dates": [
                    [date(2022, 1, 2), date(2024, 4, 3)],
                    [None, date(2023, 1, 1)],
                    [None],
                ],
            },
        )
        completed_text, nomination_text = rendering.render_reports(
            Mock(
                completed=dyks.prepare_tables(
                    completed,
                    completed.head(0),
                    date(2024, 5, 1),
                )[0],
                nominations=completed.head(0),
                statistics=dyks.prepare_tables(
                    completed,
                    completed.head(0),
                    date(2024, 5, 1),
                )[2],
            ),
        )
        parsed = mwparserfromhell.parse(completed_text)
        assert "共計3篇條目" in completed_text
        assert completed_text.index("=== 2024年 ===") < completed_text.index(
            "=== 2023年 ===",
        )
        assert "date=2022-01-02、2024-04-03" in completed_text
        assert "date=2023-01-01、日期不詳" in completed_text
        assert completed_text.index("=== 2023年 ===") < completed_text.index(
            "=== 日期不詳 ===",
        )
        assert "8888" not in completed_text
        assert not parsed.filter_comments()
        assert "aranami-member" not in completed_text
        assert "aranami-member" not in nomination_text
        assert '"data":' not in completed_text
        assert nomination_text == "# {{icon|DYKC}} \uff08無\uff09"

    @staticmethod
    def test_chart_updates_only_inline_managed_values() -> None:
        """Keep formatting, settings, and independent charts intact."""
        chart = (
            "{{Graph:Chart|type=line|xType=date\n"
            '|x=<!-- aranami begin="dyk-chart-x" -->old dates'
            '<!-- aranami end="dyk-chart-x" -->\n'
            '|y=<!-- aranami begin="dyk-chart-y" -->old counts'
            '<!-- aranami end="dyk-chart-y" -->|colors=blue}}'
        )
        original = (
            'Before<!-- aranami begin="dyk" -->old list'
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->old nominees'
            '<!-- aranami end="dykn" -->\n'
            + chart
            + "\n{{Graph:Chart|x=keep|y=these}}After"
        )
        with patch.object(
            rendering,
            "render_reports",
            return_value=("list", "nominees"),
        ):
            updated = rendering.update_text(
                original,
                Mock(statistics=(("2024-03-31", 1234), ("2024-05-01", 1235))),
            )
        assert updated == (
            original
            .replace("old list", "list")
            .replace("old nominees", "nominees")
            .replace("old dates", "2024-03-31, 2024-05-01")
            .replace("old counts", "1234, 1235")
        )

    def test_chart_markers_are_required_before_source_requests(self) -> None:
        """Reject invalid chart markers before source collection."""
        lists = (
            '<!-- aranami begin="dyk" --><!-- aranami end="dyk" -->'
            '<!-- aranami begin="dykn" --><!-- aranami end="dykn" -->'
        )
        x = (
            '<!-- aranami begin="dyk-chart-x" -->x'
            '<!-- aranami end="dyk-chart-x" -->'
        )
        y = (
            '<!-- aranami begin="dyk-chart-y" -->y'
            '<!-- aranami end="dyk-chart-y" -->'
        )
        invalid = (
            lists,
            lists + x,
            lists + y,
            lists + x + x + y,
            lists + x + y + y,
            lists + x + '<!-- aranami end="dyk-chart-y" -->'
            '<!-- aranami begin="dyk-chart-y" -->',
        )
        with (
            patch.object(dyks, "load_membership") as membership,
            patch.object(dyks, "query_pages_by_wikiproject") as query,
        ):
            for text in invalid:
                with (
                    self.subTest(text=text),
                    self.assertRaises(ValueError),  # ruff: ignore[pytest-unittest-raises-assertion]
                ):
                    dyks.prepare_report(
                        text,
                        _OfflineSite("zh", "wikipedia"),
                        date(2024, 5, 1),
                        project="Example",
                        report_title="Report",
                    )
        membership.assert_not_called()
        query.assert_not_called()

    @staticmethod
    def test_counts_precede_optional_long_outcome_titles() -> None:
        """Preserve totals and outcome counts at publication."""
        long_title = "長標題" * 100
        summary = EditSummary.with_attribution(
            dyk_job._content_summary(
                dyks.DykChanges(
                    articles=12345,
                    nominees=23456,
                    new=(long_title,),
                    passed=(long_title,),
                    failed=(long_title,),
                    removed=(long_title,),
                    added_articles=1,
                    removed_nominees=2,
                ),
            ),
        )
        assert summary.startswith(
            "12\u202f345 articles (+1/-1) and "
            "23\u202f456 nominees (+1/-2). Add nominee 1 more. "
            "Record pass for 1 more. Record failure for 1 more. "
            "Remove 1 more.",
        )
        assert summary.endswith(" [[toolforge:aranami|🌊]]")
        assert len(summary.encode()) <= MAX_EDIT_SUMMARY_BYTES
        assert summary.count("[[") == summary.count("]]")
        assert summary.count("«") == summary.count("»")

    @staticmethod
    def test_discussion_targets_require_unique_matching_board_entries() -> (
        None
    ):
        """Reject duplicate entries, different boards and outcomes."""
        changes = dyks.DykChanges(
            5,
            2,
            ("海猫络合物", "Duplicate"),
            ("Passed",),
            ("Failed",),
            ("Old",),
        )
        rows = [
            _board_entry("海猫络合物"),
            _board_entry("Duplicate"),
            _board_entry("Duplicate", "passed"),
            _board_entry("Passed", "passed"),
            {**_board_entry("Failed", "failed"), "review_url": "https://x/#a"},
            _board_entry("Old", "failed"),
        ]
        assert dyks._discussion_targets(changes, rows, _BOARD_URL) == (
            ("new", "海猫络合物", "WP:DYKN#海猫络合物"),
            ("passed", "Passed", "WP:DYKN#Passed"),
        )

    @staticmethod
    def test_discussion_link_and_article_fit_as_one_mention() -> None:
        """Keep a short target and omit the entire overlong pair."""
        title = "海猫络合物"
        long = "候選" * 50
        summary = EditSummary.with_attribution(
            dyk_job._content_summary(
                dyks.DykChanges(
                    1486,
                    2,
                    (title, long),
                    (),
                    (),
                    (),
                    added_articles=0,
                    removed_nominees=0,
                    discussions=(
                        ("new", title, "WP:DYKN#" + title),
                        ("new", long, "WP:DYKN#" + long),
                    ),
                ),
            ),
        )
        assert summary == (
            "1\u202f486 articles and 2 nominees (+2). "
            "Add nominee «[[海猫络合物]]» "
            "([[WP:DYKN#海猫络合物|talk]]) and 1 more. "
            "[[toolforge:aranami|🌊]]"
        )
        assert len(summary.encode()) <= MAX_EDIT_SUMMARY_BYTES


class TestDykUnchangedStatus(TestCase):
    """Skip statistical edits without missing visible changes."""

    def setUp(self) -> None:
        """Keep one dated article and one published candidate."""
        self.completed = pl.DataFrame({
            "title": ["Game"],
            "class": ["B"],
            "dyk_dates": [[date(2024, 1, 1), None]],
        })
        self.nominations = pl.DataFrame({
            "title": ["Candidate"],
            "class": ["C"],
        })
        self.text = (
            'Before<!-- aranami begin="dyk" -->\n共計1篇條目'
            "\n=== 2024年 ===\n"
            "# {{PJ:VG/DYK/item|Game|B|date=2024-01-01、日期不詳}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Candidate|C}}\n"
            '<!-- aranami end="dykn" -->'
            '{{Graph:Chart|x=<!-- aranami begin="dyk-chart-x" -->2024-05-01'
            '<!-- aranami end="dyk-chart-x" -->'
            '|y=<!-- aranami begin="dyk-chart-y" -->1'
            '<!-- aranami end="dyk-chart-y" -->}}After'
        )

    def test_unchanged_status_ignores_chart_sampling_dates(self) -> None:
        """Ignore chart sampling dates when source states match."""
        for text in (
            self.text,
            self.text.replace("2024-05-01", "2024-05-02"),
        ):
            assert dyks._published_statuses_match(
                text,
                self.completed,
                self.nominations,
            )

    def test_prepare_links_the_pinned_nomination_board(self) -> None:
        """Carry links and the board revision through preparation."""
        game = "海猫络合物"
        completed = self.completed.with_columns(pl.lit(1).alias("page_id"))
        nominations = self.nominations.with_columns(
            pl.lit(game).alias("title"),
            pl.lit(3).alias("page_id"),
        )
        site = _OfflineSite("zh", "wikipedia")
        head = {
            "revision_id": _PUBLISHED_REVISION,
            "text_visible": True,
            "redirect": False,
        }
        with (
            patch.object(dyks, "previous_report", return_value=None),
            patch.object(dyks, "load_membership", return_value={}),
            patch.object(
                dyks,
                "_observations",
                return_value=(completed, nominations, pl.DataFrame()),
            ),
            patch.object(dyks, "current_heads", return_value=Mock()),
            patch.object(
                dyks,
                "current_title_revisions",
                return_value={dyks._NOMINATION_BOARD: head},
            ),
            patch.object(
                dyks,
                "cached_community",
                return_value={
                    "dykc": (_PUBLISHED_REVISION, [_board_entry(game)])
                },
            ),
            patch.object(dyks, "page_url", return_value=_BOARD_URL),
            patch.object(dyks, "read_retained_revision_contents") as contents,
        ):
            report = dyks.prepare_report(
                self.text,
                site,
                date(2024, 5, 2),
                project="电子游戏",
                report_title="Report",
            )
        contents.assert_not_called()
        assert report.result.provenance["nomination_board_revision"] == (
            _PUBLISHED_REVISION
        )
        assert report.changes.discussions == (
            ("new", game, "WP:DYKN#" + game),
        )
        assert "([[WP:DYKN#海猫络合物|talk]])" in dyk_job._content_summary(
            report.changes
        )

    @staticmethod
    def test_stale_nomination_cache_needs_matching_retained_text() -> None:
        """Use a newer link only with its saved public revision."""
        site = _OfflineSite("zh", "wikipedia")
        changes = dyks.DykChanges(1, 1, ("Game",), (), (), ())
        head = {
            "revision_id": _PUBLISHED_REVISION,
            "text_visible": True,
            "redirect": False,
        }
        with (
            patch.object(dyks, "current_heads", return_value=Mock()),
            patch.object(
                dyks,
                "current_title_revisions",
                return_value={dyks._NOMINATION_BOARD: head},
            ),
            patch.object(
                dyks,
                "cached_community",
                return_value={
                    "dykc": (_ORIGINAL_REVISION, [_board_entry("Game")])
                },
            ),
            patch.object(dyks, "page_url", return_value=_BOARD_URL),
            patch.object(
                dyks, "read_retained_revision_contents", return_value={}
            ) as retained,
        ):
            assert dyks._nomination_discussions(site, changes) == changes
            retained.return_value = {
                _PUBLISHED_REVISION: Mock(text="{{DYKEntry|article=Game}}"),
            }
            observed = dyks._nomination_discussions(site, changes)
        assert observed.discussions == (("new", "Game", "WP:DYKN#Game"),)
        assert observed.discussion_revision == _PUBLISHED_REVISION

    def test_visible_changes_still_require_rendering(self) -> None:
        """Detect grade, date, title, and candidate changes."""
        cases = [
            (
                self.completed.with_columns(pl.lit("C").alias("class")),
                self.nominations,
            ),
            (
                self.completed.with_columns(pl.lit("Renamed").alias("title")),
                self.nominations,
            ),
            (
                self.completed.with_columns(
                    pl.lit([date(2024, 2, 1)], dtype=pl.List(pl.Date)).alias(
                        "dyk_dates",
                    ),
                ),
                self.nominations,
            ),
            (self.completed.head(0), self.nominations),
            (self.completed, self.nominations.head(0)),
            (
                self.completed,
                self.nominations.with_columns(pl.lit("New").alias("title")),
            ),
        ]
        for completed, nominations in cases:
            assert not dyks._published_statuses_match(
                self.text,
                completed,
                nominations,
            )
        for text in (
            self.text.replace("共計1篇", "共計2篇"),
            self.text.replace("2024-01-01", "invalid"),
            self.text.replace("|date=2024-01-01、日期不詳", ""),
        ):
            assert not dyks._published_statuses_match(
                text,
                self.completed,
                self.nominations,
            )

    def test_unchanged_job_preserves_text_without_rendering(self) -> None:
        """Keep published text and membership on a no-op pass."""
        site = _OfflineSite("zh", "wikipedia")
        context = Mock(site=site, today=date(2024, 5, 2), dry=False)
        context.report_attempt.side_effect = lambda _title: nullcontext()
        context.publish.return_value = True
        context.confirmed_revision.return_value = _ORIGINAL_REVISION
        report = _prepared_fixture(self.text, {"Game": 1, "Candidate": 2})
        report.content_unchanged = True
        report.changes = dyks.compare_reports(self.text, self.text)
        with (
            patch.object(
                dyk_job,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                dyk_job,
                "read_pages",
                return_value=[
                    Mock(
                        text=self.text,
                        latest_revision_id=_ORIGINAL_REVISION,
                    ),
                ],
            ),
            patch.object(dyks, "prepare_report", return_value=report),
            patch.object(dyk_job, "update_text") as render,
            patch.object(dyks, "save_membership") as save,
        ):
            dyk_job.run(title="Report", context=context)
        render.assert_not_called()
        context.publish.assert_called_once()
        assert context.publish.call_args.args[0].text == self.text
        save.assert_called_once_with(
            site,
            "Report",
            _ORIGINAL_REVISION,
            report.members,
        )


class TestDykEdit(TestCase):
    """Verify content processing and job-owned publication metadata."""

    @staticmethod
    def test_update_text_preserves_unmanaged_text_and_repeats() -> None:
        """Replace both lists using caller-supplied text and project."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        original_text = (
            'Introduction\n<!-- aranami begin="dyk" -->old'
            '<!-- aranami end="dyk" -->\nMiddle\n'
            '<!-- aranami begin="dykn" -->old candidates'
            '<!-- aranami end="dykn" -->\n'
            "{{Graph:Chart\n|xType=date\n"
            '|x=<!-- aranami begin="dyk-chart-x" spacing="keep" -->old x'
            '<!-- aranami end="dyk-chart-x" -->\n'
            '|y=<!-- aranami begin="dyk-chart-y" -->old y'
            '<!-- aranami end="dyk-chart-y" -->\n|width=600\n}}\nFooter'
        )
        members = pl.DataFrame(
            {
                "full_title": ["游戏甲", "游戏乙"],
                "pa_class": ["优良", "初级"],
                "pa_importance": ["高", "低"],
                "page_id": [1, 2],
                "talk_page_id": [11, 12],
                "talk_revision": [111, 112],
            },
        )
        dated = pl.DataFrame(
            {"talk_page_id": [11], "dyk_dates": [[date(2024, 1, 1)]]},
        )
        with (
            patch(
                "tasks.zhwiki.dyks.query_pages_by_wikiproject",
                return_value=members,
            ) as query_members,
            patch(
                "tasks.zhwiki.dyks.query_tags",
                side_effect=lambda _site, rows, _specs: rows.with_columns(
                    pl.Series("tags", [["DYK"], ["DYKN"]]),
                ),
            ),
            patch(
                "tasks.zhwiki.dyks._dated_pages",
                return_value=(dated, pl.DataFrame(schema=dyks.TALK_SCHEMA)),
            ),
            patch("shared.sources.wiki.read_pages") as read_pages,
        ):
            report = dyks.prepare_report(
                original_text,
                site,
                date(2024, 5, 1),
                project="Example project",
                report_title="Project:Example DYK report",
            )
            updated = rendering.update_text(original_text, report)
            repeated = _update_report(
                updated,
                site,
                date(2024, 5, 1),
                project="Example project",
                report_title="Project:Example DYK report",
            )
        read_pages.assert_not_called()
        query_members.assert_called_with(site, "Example project")
        assert isinstance(updated, str)
        assert repeated == updated
        assert "游戏甲" in updated
        assert "游戏乙" in updated
        nomination = region_content(updated, "dykn")
        assert nomination is not None
        assert "游戏甲" not in nomination
        assert updated.startswith("Introduction\n")
        assert "\nMiddle\n" in updated
        assert updated.endswith("\nFooter")
        assert region_content(updated, "dyk-chart-x") == (
            "2023-12-31, 2024-03-31, 2024-05-01"
        )
        assert region_content(updated, "dyk-chart-y") == "0, 1, 1"
        assert 'begin="dyk-chart-x" spacing="keep"' in updated
        assert "|width=600\n}}" in updated
        assert '"license"' not in updated
        assert report.members == {"游戏甲": 1, "游戏乙": 2}
        assert report.changes == dyks.compare_reports(
            original_text,
            updated,
            previous_members=report.previous_members,
            current_members=report.members,
        )
        assert report.result.tables["completed"].height == 1
        assert report.result.tables["nominations"].height == 1
        assert dyks.article_members(updated) == {
            "游戏甲": None,
            "游戏乙": None,
        }
        assert "aranami-member" not in updated

    @staticmethod
    def test_job_reads_target_and_owns_proposal_metadata() -> None:
        """Pass target text to the service and retain the source."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        context = JobContext(site, date(2024, 5, 1), dry=True)
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Old|初级}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n<!-- aranami end="dykn" -->'
        )
        updated = original.replace("Old", "Renamed").replace("初级", "优良")
        page = Mock(text=original, latest_revision_id=_ORIGINAL_REVISION)
        title = "WikiProject:电子游戏/新条目推荐"
        with (
            patch.object(
                dyk_job,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                dyk_job,
                "read_pages",
                return_value=[page],
            ) as read_pages,
            patch.object(
                dyk_job,
                "update_text",
                side_effect=lambda _original, report, **_: report.text,
            ),
            patch.object(
                dyks,
                "prepare_report",
                side_effect=lambda original, *_args, **_kwargs: _job_fixture(
                    original,
                    updated,
                    {"Renamed": 1},
                    site,
                    title,
                ),
            ) as prepare_report,
            patch.object(dyks, "load_membership", return_value={"Old": 1}),
            patch.object(dyks, "save_membership") as save,
        ):
            dyk_job.run(context=context)
        read_pages.assert_called_once_with(site, [title])
        prepare_report.assert_called_once_with(
            original,
            site,
            context.today,
            project="电子游戏",
            report_title=title,
            original_revision=_ORIGINAL_REVISION,
            persist=False,
        )
        [edit] = context.edits
        assert edit.site is site
        assert edit.title == title
        assert edit.original_text == original
        assert edit.text == updated
        assert (
            edit.summary
            == "1 article and 0 nominees. [[toolforge:aranami|🌊]]"
        )
        assert "aranami-member" not in edit.text
        save.assert_called_once_with(
            site,
            title,
            _ORIGINAL_REVISION,
            {"Old": 1},
        )
        page.save.assert_not_called()

    @staticmethod
    def test_summary_counts_articles_and_nominees_separately() -> None:
        """Count each managed list, including active repeat nominees."""
        ranges = (
            '<!-- aranami begin="dyk" -->{completed}'
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->{nominated}'
            '<!-- aranami end="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Unmanaged|初级}}"
        )
        cases = (
            ((), (), "0 articles and 0 nominees."),
            ((), ("Candidate",), "0 articles and 1 nominee."),
            (("Completed",), (), "1 article and 0 nominees."),
            (
                ("Repeat", "Other"),
                ("Repeat", "Other"),
                "2 articles and 2 nominees.",
            ),
        )
        for completed, nominated, expected in cases:
            text = ranges.format(
                completed="\n".join(
                    f"# {{{{PJ:VG/DYK/item|{title}|初级"
                    "|date=2023-01-01、2024-05-01}}"
                    for title in completed
                ),
                nominated="\n".join(
                    f"# {{{{PJ:VG/DYK/item|{title}|初级}}}}"
                    for title in nominated
                )
                or "# {{icon|DYKC}}\uff08無\uff09",
            )
            assert (
                dyk_job._content_summary(dyks.compare_reports(text, text))
                == expected
            )

    @staticmethod
    def test_membership_changes_cover_completed_and_nominated_items() -> None:
        """Describe additions and removals while recognizing renames."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Old|初级}}\n"
            "# {{PJ:VG/DYK/item|Removed|初级}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Candidate|初级}}\n"
            '<!-- aranami end="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Unmanaged|初级}}"
        )
        updated = original.replace("Old", "Renamed").replace("初级", "优良")
        updated = updated.replace(
            "# {{PJ:VG/DYK/item|Removed|优良}}",
            "# {{PJ:VG/DYK/item|Added|优良}}",
        )
        assert dyk_job._content_summary(
            dyks.compare_reports(
                original,
                updated,
                previous_members={"Old": 1, "Removed": 2, "Candidate": 3},
                current_members={"Renamed": 1, "Added": 4, "Candidate": 3},
            ),
        ) == (
            "2 articles (+1/-1) and 1 nominee. Record pass for «[[Added]]». "
            "Remove «[[Removed]]»."
        )
        assert "Unmanaged" not in dyks.article_members(updated)
        assert dyks.article_members(updated, range_name="dykn") == {
            "Candidate": None,
        }
        assert dyks.article_members(updated, range_name="dyk") == {
            "Renamed": None,
            "Added": None,
        }
        annotated = updated.replace(
            "{{PJ:VG/DYK/item|Renamed|优良}}",
            '{{PJ:VG/DYK/item|Renamed|优良}}<!-- aranami-member id="1" -->',
        )
        assert dyks.article_members(annotated) == dyks.article_members(updated)

    @staticmethod
    def test_candidate_promotion_reports_passed_nominee() -> None:
        """Count each passed nominee once."""
        ranges = (
            '<!-- aranami begin="dyk" -->{completed}'
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->{nominated}'
            '<!-- aranami end="dykn" -->'
        )
        item = "\n# {{PJ:VG/DYK/item|Game|初级}}\n"
        original = ranges.format(completed="\n", nominated=item)
        updated = ranges.format(completed=item, nominated="\n")
        assert dyk_job._content_summary(
            dyks.compare_reports(original, updated),
        ) == (
            "1 article (+1) and 0 nominees (-1). Record pass for «[[Game]]»."
        )

    @staticmethod
    def test_summary_distinguishes_new_passed_and_failed_nominees() -> None:
        """Label simultaneous new, passed, and failed nominations."""
        ranges = (
            '<!-- aranami begin="dyk" -->{completed}'
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->{nominated}'
            '<!-- aranami end="dykn" -->'
        )
        historical = "\n# {{PJ:VG/DYK/item|Historical|初级|date=2023-01-01}}\n"
        original = ranges.format(
            completed=historical,
            nominated=(
                "\n# {{PJ:VG/DYK/item|Passed|初级}}\n"
                "# {{PJ:VG/DYK/item|花园多惠|初级}}\n"
            ),
        )
        updated = ranges.format(
            completed=(
                historical
                + "# {{PJ:VG/DYK/item|Passed|优良|date=2024-05-01}}\n"
            ),
            nominated="\n# {{PJ:VG/DYK/item|New|初级}}\n",
        )
        assert dyk_job._content_summary(
            dyks.compare_reports(original, updated),
        ) == (
            "2 articles (+1) and 1 nominee (+1/-2). Add nominee «[[New]]». "
            "Record pass for «[[Passed]]». Record failure for «[[花园多惠]]»."
        )

    @staticmethod
    def test_candidate_promotion_matches_normalized_title_without_ids() -> (
        None
    ):
        """Recognize promotions without a membership snapshot."""
        original = (
            '<!-- aranami begin="dyk" -->\n<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Video_Game|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Video Game|优良|date=2024-05-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        assert dyk_job._content_summary(
            dyks.compare_reports(original, updated),
        ) == (
            "1 article (+1) and 0 nominees (-1). Record pass for «[[Video "
            "Game]]»."
        )

    @staticmethod
    def test_cached_identity_recognizes_rename_during_promotion() -> None:
        """Recognize success when the candidate is also renamed."""
        original = (
            '<!-- aranami begin="dyk" -->\n<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Old name|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|New name|优良|date=2024-05-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        assert dyk_job._content_summary(
            dyks.compare_reports(
                original,
                updated,
                previous_members={"Old name": 1},
                current_members={"New name": 1},
            ),
        ) == (
            "1 article (+1) and 0 nominees (-1). Record pass for «[[New "
            "name]]»."
        )

    @staticmethod
    def test_repeat_nomination_passes_when_completed_date_is_added() -> None:
        """Recognize repeat success from its new date."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级|date=2023-01-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = original.replace(
            "date=2023-01-01",
            "date=2023-01-01、2024-05-01",
        ).replace("# {{PJ:VG/DYK/item|Game|初级}}\n", "")
        assert dyk_job._content_summary(
            dyks.compare_reports(original, updated),
        ) == ("1 article and 0 nominees (-1). Record pass for «[[Game]]».")

    @staticmethod
    def test_unchanged_historical_completion_leaves_outcome_unknown() -> None:
        """Keep ambiguous historical outcomes unlabeled."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级|date=2023-01-01、2023-04-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = (
            original
            .replace("# {{PJ:VG/DYK/item|Game|初级}}\n", "")
            .replace("2023-01-01、2023-04-01", "2023-04-01、2023-01-01")
            .replace("初级", "优良")
        )
        assert (
            dyk_job._content_summary(dyks.compare_reports(original, updated))
            == "1 article and 0 nominees (-1)."
        )

    @staticmethod
    def test_delayed_candidate_cleanup_does_not_reverse_a_pass() -> None:
        """Preserve success after delayed candidate cleanup."""
        ranges = (
            '<!-- aranami begin="dyk" -->{completed}'
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->{nominated}'
            '<!-- aranami end="dykn" -->'
        )
        candidate = "\n# {{PJ:VG/DYK/item|Game|初级}}\n"
        completed = "\n# {{PJ:VG/DYK/item|Game|初级|date=2024-05-01}}\n"
        original = ranges.format(completed="\n", nominated=candidate)
        passed = ranges.format(completed=completed, nominated=candidate)
        cleaned = ranges.format(completed=completed, nominated="\n")
        assert dyk_job._content_summary(
            dyks.compare_reports(original, passed),
        ) == ("1 article (+1) and 1 nominee. Record pass for «[[Game]]».")
        assert (
            dyk_job._content_summary(dyks.compare_reports(passed, cleaned))
            == "1 article and 0 nominees (-1)."
        )

    @staticmethod
    def test_repeat_pass_survives_delayed_candidate_cleanup() -> None:
        """Report repeat success before candidate cleanup."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级|date=2023-01-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        passed = original.replace(
            "date=2023-01-01",
            "date=2023-01-01、2024-05-01",
        )
        cleaned = passed.replace("# {{PJ:VG/DYK/item|Game|初级}}\n", "")
        assert dyk_job._content_summary(
            dyks.compare_reports(original, passed),
        ) == ("1 article and 1 nominee. Record pass for «[[Game]]».")
        assert (
            dyk_job._content_summary(dyks.compare_reports(passed, cleaned))
            == "1 article and 0 nominees (-1)."
        )

    @staticmethod
    def test_unknown_completion_date_does_not_imply_repeat_success() -> None:
        """Require a valid new date before reporting repeat success."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级|date=2023-01-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = original.replace(
            "date=2023-01-01",
            "date=2023-01-01、日期不詳",
        )
        assert (
            dyk_job._content_summary(dyks.compare_reports(original, updated))
            == "1 article and 1 nominee."
        )

    @staticmethod
    def test_same_title_with_another_id_does_not_pass_previous_candidate() -> (
        None
    ):
        """Distinguish a replacement article from the prior nominee."""
        original = (
            '<!-- aranami begin="dyk" -->\n<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|优良|date=2024-05-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        assert dyk_job._content_summary(
            dyks.compare_reports(
                original,
                updated,
                previous_members={"Game": 1},
                current_members={"Game": 2},
            ),
        ) == (
            "1 article (+1) and 0 nominees (-1). Record pass for "
            "«[[Game]]». Record failure for «[[Game]]»."
        )

    @staticmethod
    def test_removed_completed_article_is_not_a_failed_nominee() -> None:
        """Keep historical removals separate from failed nominations."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Historical|初级|date=2023-01-01}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        updated = original.replace(
            "# {{PJ:VG/DYK/item|Historical|初级|date=2023-01-01}}\n",
            "",
        )
        assert dyk_job._content_summary(
            dyks.compare_reports(original, updated),
        ) == ("0 articles (-1) and 0 nominees. Remove «[[Historical]]».")

    @staticmethod
    def test_long_nominee_summary_keeps_complete_links_with_attribution() -> (
        None
    ):
        """Fit multibyte outcomes and attribution in the byte limit."""
        ranges = (
            '<!-- aranami begin="dyk" -->{completed}'
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->{nominated}'
            '<!-- aranami end="dykn" -->'
        )
        short_title = "新遊戲" * 6
        new_title = "花园多惠" * 30
        passed_title = "成功" * 60
        failed_title = "失敗" * 60
        original = ranges.format(
            completed="\n",
            nominated=f"\n# {{{{PJ:VG/DYK/item|{failed_title}|初级}}}}\n",
        )
        updated = ranges.format(
            completed=(
                f"\n# {{{{PJ:VG/DYK/item|{passed_title}|初级"
                "|date=2024-05-01}}\n"
            ),
            nominated=(
                f"\n# {{{{PJ:VG/DYK/item|{short_title}|初级}}}}\n"
                f"# {{{{PJ:VG/DYK/item|{new_title}|初级}}}}\n"
            ),
        )
        summary = EditSummary.with_attribution(
            dyk_job._content_summary(dyks.compare_reports(original, updated)),
        )
        assert len(summary.encode("utf-8")) <= MAX_EDIT_SUMMARY_BYTES
        assert summary.startswith("1 article (+1) and 2 nominees (+2/-1).")
        assert summary.endswith(
            "[[toolforge:aranami|🌊]]",
        )
        assert f"«[[{short_title}]]»" in summary
        assert summary.count("«") == summary.count("»")
        assert summary.count("[[") == summary.count("]]")
        assert {
            str(link.title)
            for link in mwparserfromhell.parse(summary).filter_wikilinks()
        } <= {
            short_title,
            new_title,
            passed_title,
            failed_title,
            "toolforge:aranami",
        }

    @staticmethod
    def test_uncached_title_membership_and_grade_only_changes() -> None:
        """Ignore class changes in unmarked template items."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Video_Game|初级}}\n"
            '<!-- aranami end="dyk" -->'
        )
        updated = original.replace("Video_Game", "Video Game").replace(
            "初级",
            "优良",
        )
        assert (
            dyk_job._content_summary(dyks.compare_reports(original, updated))
            == "1 article and 0 nominees."
        )

    @staticmethod
    def test_clean_candidate_promotion_and_rename_use_cached_ids() -> None:
        """Recognize promotions and renames from cached identities."""
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Removed|初级}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            "# {{PJ:VG/DYK/item|Candidate|初级}}\n"
            '<!-- aranami end="dykn" -->'
        )
        updated = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Renamed|优良|date=2024-01-01}}\n"
            "# {{PJ:VG/DYK/item|Added|初级|date=2024-01-02}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        site = _OfflineSite("zh", "wikipedia")
        context = Mock(site=site, today=date(2024, 5, 1), dry=False)
        context.report_attempt.side_effect = lambda _title: nullcontext()
        context.publish.return_value = True
        context.confirmed_revision.return_value = _PUBLISHED_REVISION
        with (
            patch.object(
                dyk_job,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                dyk_job,
                "read_pages",
                return_value=[
                    Mock(text=original, latest_revision_id=_ORIGINAL_REVISION),
                ],
            ),
            patch.object(
                dyk_job,
                "update_text",
                side_effect=lambda _original, report, **_: report.text,
            ),
            patch.object(
                dyks,
                "prepare_report",
                side_effect=lambda original, *_args, **_kwargs: _job_fixture(
                    original,
                    updated,
                    {"Renamed": 1, "Added": 3},
                    site,
                    "Report",
                ),
            ) as prepare,
            patch.object(
                dyks,
                "load_membership",
                return_value={"Candidate": 1, "Removed": 2},
            ),
            patch.object(dyks, "save_membership") as save,
        ):
            dyk_job.run(title="Report", context=context)
        prepare.assert_called_once()
        [call] = context.publish.call_args_list
        edit = call.args[0]
        assert edit.summary == (
            "2 articles (+2/-1) and 0 nominees (-1). Record pass for "
            "«[[Added]]» and «[[Renamed]]». Remove «[[Removed]]»."
        )
        assert "aranami-member" not in edit.text
        save.assert_called_once_with(
            site,
            "Report",
            _PUBLISHED_REVISION,
            {"Renamed": 1, "Added": 3},
        )

    @staticmethod
    def test_repeated_dry_runs_save_only_original_membership() -> None:
        """Keep original identities through repeated previews."""
        site = _OfflineSite("zh", "wikipedia")
        context = Mock(site=site, today=date(2024, 5, 1), dry=True)
        context.report_attempt.side_effect = lambda _title: nullcontext()
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        updated = original.replace(
            '<!-- aranami end="dyk" -->',
            '# {{PJ:VG/DYK/item|Added|初级}}\n<!-- aranami end="dyk" -->',
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(
                report_membership.Path,
                "cwd",
                return_value=Path(directory),
            ),
            patch.object(
                dyk_job,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                dyk_job,
                "read_pages",
                return_value=[
                    Mock(text=original, latest_revision_id=_ORIGINAL_REVISION),
                ],
            ),
            patch.object(
                dyk_job,
                "update_text",
                side_effect=lambda _original, report, **_: report.text,
            ),
            patch.object(
                dyks,
                "prepare_report",
                side_effect=lambda original, *_args, **_kwargs: _job_fixture(
                    original,
                    updated,
                    {"Game": 1, "Added": 2},
                    site,
                    "Report",
                ),
            ) as prepare,
        ):
            dyk_job.run(title="Report", context=context)
            dyk_job.run(title="Report", context=context)
            assert dyks.load_membership(
                site,
                "Report",
                _ORIGINAL_REVISION,
            ) == {
                "Game": 1,
            }
            assert (
                dyks.load_membership(site, "Report", _PUBLISHED_REVISION) == {}
            )
        assert prepare.call_count == 2  # ruff: ignore[magic-value-comparison]
        summaries = [
            call.args[0].summary for call in context.publish.call_args_list
        ]
        assert (
            summaries
            == [
                (
                    "2 articles (+1) and 0 nominees. "
                    "Record pass for «[[Added]]»."
                ),
            ]
            * 2
        )

    def test_failed_publication_does_not_save_membership(self) -> None:
        """Preserve cached identities when publication fails."""
        site = _OfflineSite("zh", "wikipedia")
        context = Mock(site=site, today=date(2024, 5, 1), dry=False)
        context.report_attempt.side_effect = lambda _title: nullcontext()
        context.publish.return_value = True
        context.publish.side_effect = RuntimeError("publication failed")
        original = (
            '<!-- aranami begin="dyk" -->\n'
            "# {{PJ:VG/DYK/item|Game|初级}}\n"
            '<!-- aranami end="dyk" -->\n'
            '<!-- aranami begin="dykn" -->\n'
            '<!-- aranami end="dykn" -->'
        )
        with (
            patch.object(
                dyk_job,
                "job_run",
                return_value=nullcontext(context),
            ),
            patch.object(
                dyk_job,
                "read_pages",
                return_value=[
                    Mock(text=original, latest_revision_id=_ORIGINAL_REVISION),
                ],
            ),
            patch.object(
                dyk_job,
                "update_text",
                side_effect=lambda _original, report, **_: report.text,
            ),
            patch.object(
                dyks,
                "prepare_report",
                side_effect=lambda original, *_args, **_kwargs: _job_fixture(
                    original,
                    original,
                    {"Game": 1},
                    site,
                    "Report",
                ),
            ),
            patch.object(dyks, "load_membership", return_value={"Game": 1}),
            patch.object(dyks, "save_membership") as save,
            self.assertRaises(RuntimeError),  # ruff: ignore[pytest-unittest-raises-assertion]
        ):
            dyk_job.run(title="Report", context=context)
        save.assert_not_called()


def _job_fixture(
    original: str,
    text: str,
    members: dict[str, int | None],
    site: BaseSite,
    title: str,
) -> Mock:
    """Supply change metadata without collecting publication fixtures.

    Returns:
        Prepared report carrying validated previous identity facts.
    """
    previous = {
        member: dyks.load_membership(site, title, _ORIGINAL_REVISION).get(
            member,
        )
        for member in dyks.article_members(original)
    }
    prepared = _prepared_fixture(text, members)
    prepared.previous_members = previous
    prepared.changes = dyks.compare_reports(
        original,
        text,
        previous_members=previous,
        current_members=members,
    )
    return prepared
