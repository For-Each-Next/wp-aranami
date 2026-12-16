"""Verify audited lists, stable identities, and independent checks."""

# Counts and source revisions are assertions about audited fixtures.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data.articles import history_store
from data.caching import consistency as cache
from data.consistency import valid_result
from tasks.zhwiki import consistency_lists as lists
from tasks.zhwiki.homepage import saved_subjects

_FIXTURES = Path(__file__).parents[1] / "fixtures/consistency"
_NOW = dt.datetime(2026, 11, 2, tzinfo=dt.UTC)
_STAMP = dt.datetime(2026, 11, 1, 3, 24, 26, tzinfo=dt.UTC)
_GA = lists.LIST_CONTRACTS[2]
_SOURCE = (
    "== 当前优良条目 ==\n"
    "=== 遊戲作品 ===\n"
    "==== 1980年代 ====\n"
    "# {{icon|GA}} [[:Old_name|舊作]]<small>\uff082020-01-01\uff09</small>\n"
    "=== 其他 ===\n"
    "# {{icon|GA}} [[:Former]]<small>\uff082019-03-04\uff09</small>\n"
    "== 撤销内容 ==\n"
    "# {{icon|GA}} [[:Missing]]<small>\uff082018-01-01\uff09</small>\n\n"
)
_FILES = (
    "fa-92059899",
    "acc-91872763",
    "ga-94409217",
    "bpca-91951615",
)


def _members() -> pl.DataFrame:
    """Provide observed article grades and actual revision identities.

    Returns:
        One renamed, one missing, and one downgraded current article.
    """
    return pl.DataFrame({
        "page_id": [1, 2, 3],
        "page_namespace": [0, 0, 0],
        "full_title": ["New name", "Missing", "Former"],
        "pa_class": ["GA", "GA", "C"],
        "pa_importance": ["高", "中", "低"],
        "talk_revision": [101, 102, 103],
    })


def _reader() -> Mock:
    """Return a list reader with a verified whole-page redirect."""
    read = Mock(site=OfflineSite("zh", "wikipedia"))
    read.sources = {
        _GA.title: {
            "url": "https://zh.wikipedia.org/w/index.php?oldid=94409217"
        }
    }
    read.source_timestamps = {_GA.title: _STAMP}
    read.source_page_ids = {_GA.title: 500}
    read.source_redirects = {"Old name"}
    read.return_value = _SOURCE.replace("\n", "\r\n")
    read.revision_id.return_value = 94409217
    read.resolve_page_id.side_effect = {"Old name": 1, "Former": 3}.get
    read.resolve.side_effect = {"Old name": "New name", "Former": "Former"}.get
    return read


def _history(*events: tuple[str, dt.date | None]) -> pl.DataFrame:
    """Return retained quality actions on the missing article."""
    return pl.DataFrame(
        [
            {
                "page_id": 2,
                "talk_page_id": 22,
                "revision_id": 102,
                "events": [
                    {
                        "kind": "quality",
                        "grade": "GA",
                        "action": action,
                        "date": day,
                    }
                    for action, day in events
                ],
            }
        ],
        schema=history_store.SCHEMA,
    )


def _report(
    read: Mock, history: pl.DataFrame | None = None, *, hidden: int = 0
) -> dict:
    """Return a complete isolated report for the GA list."""
    members = _members().with_columns(
        talk_page_id=pl.col("page_id") + 20, talk_deleted=pl.lit(hidden)
    )
    with (
        patch.object(lists, "LIST_CONTRACTS", (_GA,)),
        patch.object(lists, "collect_quarter_check", return_value=([], {})),
    ):
        items, checks = lists.collect_list_checks(
            read, members, now=_NOW, history=history
        )
    return {
        "schema": 1,
        "wiki": "zhwiki",
        "project": "电子游戏",
        "checked_at": _NOW.isoformat(),
        "items": items,
        "checks": checks[:-1],
        "sources": [],
    }


class TestProjectListContracts(TestCase):
    """Use exact audited pages as executable source contracts."""

    @staticmethod
    def test_audited_fixtures_keep_only_current_sections() -> None:
        """Exclude former content and nomination transclusions."""
        site = OfflineSite("zh", "wikipedia")
        for contract, name, count in zip(
            lists.LIST_CONTRACTS,
            _FILES,
            (36, 0, 216, 7),
            strict=True,
        ):
            text = (_FIXTURES / f"{name}.wikitext").read_text()
            rows = lists.parse_current_list(text, site, contract)
            assert rows.height == count
            assert rows["title"].n_unique() == count

    def test_absent_or_malformed_source_never_establishes_empty(self) -> None:
        """Require headings, grade icons, and explicit empty markers."""
        contract = lists.LIST_CONTRACTS[1]
        text = (_FIXTURES / "acc-91872763.wikitext").read_text()
        site = OfflineSite("zh", "wikipedia")
        for invalid in (
            "",
            text.replace("\uff08無\uff09", ""),
            text.replace("当前甲级条目", "未知条目"),
            text.replace("{{class/icon|a}}", "{{class/icon|ga}}"),
        ):
            with (
                self.subTest(invalid=invalid[:70]),
                self.assertRaises(ValueError),
            ):
                lists.parse_current_list(invalid, site, contract)

    @staticmethod
    def test_current_ids_detect_missing_and_extra_without_rename_noise() -> (
        None
    ):
        """Compare stable identities and retain observed revisions."""
        read = Mock()
        read.site = OfflineSite("zh", "wikipedia")
        read.sources = {
            lists.LIST_CONTRACTS[2].title: {
                "url": "https://zh.wikipedia.org/w/index.php?oldid=94409217",
            },
        }
        read.side_effect = lambda _title: (
            "== 当前优良条目 ==\n"
            "# {{icon|GA}} [[:Old name]]"
            "<small>\uff082020-01-01\uff09</small>\n"
            "# {{icon|GA}} [[:Former]]<small>\uff082020-01-01\uff09</small>\n"
        )
        read.resolve_page_id.side_effect = {"Old name": 1, "Former": 3}.get
        read.resolve.side_effect = {
            "Old name": "New name",
            "Former": "Former",
        }.get
        with (
            patch.object(lists, "LIST_CONTRACTS", lists.LIST_CONTRACTS[2:3]),
            patch.object(
                lists,
                "collect_quarter_check",
                return_value=([], {}),
            ),
        ):
            items, checks = lists.collect_list_checks(
                read,
                _members(),
                now=_NOW,
            )
        assert checks[0]["status"] == "complete"
        assert {(row["title"], row["kind"]) for row in items} == {
            ("Missing", "project_list_missing"),
            ("Former", "project_list_extra"),
        }
        assert {row["checked_revision"] for row in items} == {94409217}
        assert {row["source_revision"] for row in items} == {102, 103}
        assert all(row["source_timestamp"] is None for row in items)
        assert not read.save.called

    @staticmethod
    def test_saved_subjects_rejoin_direct_titles_without_requests() -> None:
        """Reuse checked list content under new membership grades."""
        contract = lists.LIST_CONTRACTS[2]
        read = Mock(site=OfflineSite("zh", "wikipedia"))
        read.sources = {
            contract.title: {
                "url": "https://zh.wikipedia.org/w/index.php?oldid=94409217",
            },
        }
        read.return_value = (
            "== 当前优良条目 ==\n"
            "# {{icon|GA}} [[:New name]]"
            "<small>\uff082020-01-01\uff09</small>\n"
        )
        read.revision_id.return_value = 94409217
        read.source_page_ids = {contract.title: 500}
        read.source_timestamps = {contract.title: _STAMP}
        read.resolve_many.side_effect = AssertionError
        members = (
            _members()
            .head(1)
            .with_columns(pl.lit(0).alias("page_is_redirect"))
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(lists, "LIST_CONTRACTS", (contract,)),
            patch.object(
                lists, "collect_quarter_check", return_value=([], {})
            ),
        ):
            path = Path(directory) / "subjects.parquet"
            with saved_subjects(path):
                items, checks = lists.collect_list_checks(
                    read, members, now=_NOW
                )
            assert checks[0]["status"] == "complete"
            assert not items
            with (
                saved_subjects(path),
                patch.object(
                    lists, "parse_current_list", side_effect=AssertionError
                ),
            ):
                items, checks = lists.collect_list_checks(
                    read,
                    members.with_columns(pl.lit("C").alias("pa_class")),
                    now=_NOW,
                )
            assert checks[0]["status"] == "complete"
            assert items[0]["kind"] == "project_list_extra"
            assert items[0]["list_repair"]["listed_title"] == "New name"
            assert items[0]["list_repair"]["date"] == "2020-01-01"
            read.resolve_many.assert_not_called()

    @staticmethod
    def test_each_operation_survives_the_actual_parquet_cache() -> None:
        """Retain original labels and a full revision digest."""
        read = _reader()
        history = _history(
            ("added", dt.date(2020, 1, 1)),
            ("removed", dt.date(2021, 2, 1)),
            ("added", dt.date(2024, 3, 21)),
        )
        report = _report(read, history)
        assert valid_result(report)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "consistency.parquet"
            cache.save(path, {"data": report})
            assert cache.read(path) == {"data": report}
        common = {
            "page_id": 500,
            "timestamp": _STAMP.isoformat(),
            "sha256": hashlib.sha256(_SOURCE.encode()).hexdigest(),
            "grade": "GA",
        }
        assert {
            item["title"]: item["list_repair"] for item in report["items"]
        } == {
            "Missing": {
                **common,
                "operation": "add",
                "listed_title": None,
                "date": "2024-03-21",
                "sections": ["1980年代", "其他"],
            },
            "Former": {
                **common,
                "operation": "remove",
                "listed_title": "Former",
                "date": "2019-03-04",
                "sections": [],
            },
            "New name": {
                **common,
                "operation": "redirect",
                "listed_title": "Old_name",
                "date": "2020-01-01",
                "sections": [],
            },
        }
        read.save.assert_not_called()

    @staticmethod
    def test_add_dates_require_visible_current_promotion_evidence() -> None:
        """Exclude edits and previous listings as date evidence."""
        added = ("added", dt.date(2024, 2, 1))
        history = _history(added)
        for snapshots, flags in (
            (None, 0),
            (history, 1),
            (history.with_columns(revision_id=pl.lit(99, dtype=pl.Int64)), 0),
            (history.with_columns(talk_page_id=pl.lit(33, dtype=pl.Int64)), 0),
            (_history(added, ("removed", dt.date(2025, 1, 1))), 0),
            (_history(added, ("removed", None)), 0),
        ):
            result = _report(_reader(), snapshots, hidden=flags)
            added_row = next(
                row for row in result["items"] if row["title"] == "Missing"
            )
            assert added_row["list_repair"]["date"] is None

    @staticmethod
    def test_unproven_redirect_and_revision_never_offer_a_change() -> None:
        """Skip a converted spelling or unbound revision."""
        read = _reader()
        read.source_redirects = set()
        items = _report(read)["items"]
        assert {row["title"] for row in items} == {"Missing", "Former"}
        read.source_redirects = {"Old name"}
        read.revision_id.return_value = 94409218
        items = _report(read)["items"]
        assert {row["title"] for row in items} == {"Missing", "Former"}
        assert all("list_repair" not in row for row in items)

    @staticmethod
    def test_ambiguous_identity_and_structure_block_proposals() -> None:
        """Two spellings of one subject cannot support a row edit."""
        read = _reader()
        read.resolve_page_id.return_value = 1
        read.resolve_page_id.side_effect = None
        assert _report(read)["checks"][0]["status"] == "unsupported"
        for invalid in (
            _SOURCE.replace("=== 其他 ===", "=== 1980年代 ==="),
            _SOURCE.replace("# {{icon|GA}} [[:Former", "* [[:Former"),
            _SOURCE.replace("{{icon|GA}}", "{{icon|GA|extra}}"),
        ):
            read = _reader()
            read.return_value = invalid
            report = _report(read)
            assert not report["items"]
            assert report["checks"][0]["status"] == "unsupported"

    @staticmethod
    def test_list_extensions_reject_arbitrary_or_mismatched_fields() -> None:
        """Check ownership, value bounds and operation scope."""
        report = _report(_reader())
        item = next(
            row for row in report["items"] if row["title"] == "Missing"
        )
        assert valid_result(report)
        for change in (
            {"operation": "remove"},
            {"grade": "FA"},
            {"page_id": True},
            {"page_id": 2},
            {"page_id": 2**53},
            {"timestamp": _NOW.isoformat()},
            {"sha256": "z" * 64},
            {"sections": ["First", "First"]},
            {"sections": ["{{unsafe}}"]},
            {"sections": [str(index) for index in range(65)]},
            {"date": "2024-02-31"},
            {"listed_title": "Guess"},
            {"original_text": _SOURCE},
        ):
            altered = {
                **item,
                "list_repair": {**item["list_repair"], **change},
            }
            assert not valid_result({**report, "items": [altered]})
        for change in (
            {"id": "Bad ID"},
            {"checked_title": "WikiProject:电子游戏"},
            {"checked_revision": 94409218},
            {"assessment_class": "乙上"},
            {"title": "A|B"},
        ):
            assert not valid_result({**report, "items": [{**item, **change}]})

    @staticmethod
    def test_sources_fail_independently_and_distinguish_bad_markup() -> None:
        """A failed list does not skip later contract validation."""
        read = Mock()
        read.site = OfflineSite("zh", "wikipedia")
        read.side_effect = [OSError("offline"), "unsupported"]
        with (
            patch.object(lists, "LIST_CONTRACTS", lists.LIST_CONTRACTS[:2]),
            patch.object(
                lists,
                "collect_quarter_check",
                return_value=([], {}),
            ),
        ):
            items, checks = lists.collect_list_checks(
                read,
                _members(),
                now=_NOW,
            )
        assert items == []
        assert [row.get("status") for row in checks[:2]] == [
            "unavailable",
            "unsupported",
        ]
