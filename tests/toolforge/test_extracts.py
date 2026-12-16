"""Verify reusable homepage introductions and their Parquet cache."""

# Fixture counts and clocks are literal regression assertions.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import Mock, call, patch

import polars as pl

from data.caching.extracts import ExtractCache
from shared.support.cache import ParquetCache
from shared.support.retries import RetryLaterError

if TYPE_CHECKING:
    from collections.abc import Callable


class ExtractFixture(TestCase):
    """Provide a controlled source and disposable checkpoint."""

    def setUp(self) -> None:
        """Prepare a disposable cache and fake summary source."""
        self.clock = dt.datetime(2026, 10, 20, 15, tzinfo=dt.UTC)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "extracts.parquet"
        self.fetch = Mock(return_value="第一句。 第二句。第三句。第四句。")
        self.records = [{"title": "Game", "date": "2026-10-19", "views": 0}]
        self.members = pl.DataFrame({
            "page_id": [1, 2],
            "full_title": ["Game", "Other"],
            "page_namespace": [0, 0],
            "page_revision": [11, 22],
            "page_touched": [self.clock, self.clock],
            "page_deleted": [0, 0],
            "page_is_redirect": [0, 0],
        })

    def _cache(
        self,
        hours: float = 0,
        *,
        should_yield: Callable[[], bool] | None = None,
    ) -> ExtractCache:
        """Read persisted observations using a controlled refresh clock.

        Returns:
            A fresh cache instance without any network request.
        """
        return ExtractCache(
            self.path,
            self.clock + dt.timedelta(hours=hours),
            self.fetch,
            membership=self.members,
            should_yield=should_yield,
        )

    def _write(
        self,
        frame: pl.DataFrame,
        contract: str = "article-extracts:4:zhwiki",
    ) -> None:
        """Write typed fixture observations with a parser contract.

        Args:
            frame: Complete synthetic introduction observations.
            contract: Parser identity recorded in cache metadata.
        """
        ParquetCache(
            schema=frame.schema,
            contract=contract,
            max_rows=10_000,
            max_bytes=8 * 1024 * 1024,
        ).write(self.path, frame)


class TestArticleExtractCache(ExtractFixture):
    """Reuse article text across reports, restarts, and failures."""

    def test_reuses_duplicate_titles_across_reports_and_restarts(self) -> None:
        """Fetch once while preserving repeated appearances."""
        cache = self._cache()
        records = [*self.records, {"title": "Game", "date": None}]
        enriched = cache.enrich(records)
        assert [row["extract"] for row in enriched] == [
            "第一句。 第二句。第三句。",
        ] * 2
        assert enriched[0]["views"] == 0
        assert records[0] == self.records[0]
        assert "extract" not in records[0]
        assert cache.enrich(self.records) == enriched[:1]
        cache.save()
        assert self._cache(hours=23).enrich(self.records) == enriched[:1]
        assert self.fetch.call_args_list == [
            call("Game", "zh", 1, 11),
            call("Game", "zh-hans", 1, 11),
            call("Game", "zh-hant", 1, 11),
            call("Game", "zh-tw", 1, 11),
            call("Game", "zh-hk", 1, 11),
        ]
        self.fetch.return_value = "更新的简介。"
        assert self._cache(hours=24).enrich(self.records) == enriched[:1]
        assert self.fetch.call_count == 5
        self.members = self.members.with_columns(
            page_revision=pl.Series([12, 22])
        )
        assert (
            self._cache(hours=24.25).enrich(self.records)[0]["extract"]
            == "更新的简介。"
        )
        assert self.fetch.call_count == 10
        self.fetch.assert_called_with("Game", "zh-hk", 1, 12)

    def test_empty_original_recovers_without_an_edit(self) -> None:
        """Retry only the original after a day of empty responses."""
        self.fetch.return_value = None
        cache = self._cache()
        assert cache.enrich(self.records)[0]["extract"] is None
        cache.save()
        assert self._cache(hours=23).enrich(self.records)[0]["extract"] is None
        assert self.fetch.call_count == 5
        self.fetch.reset_mock()
        self.fetch.return_value = "恢复。"
        [row] = self._cache(hours=24).enrich(self.records)
        assert row["extract_zh"] == "恢复。"
        assert row["extract"] is None
        self.fetch.assert_called_once_with("Game", "zh", 1, 11)

    def test_only_unverified_public_originals_are_pending(self) -> None:
        """Distinguish an unread page from a verified empty lead."""
        rows = [*self.records, {"title": "Other"}, {"title": "Missing"}]
        cache = self._cache()
        assert cache.pending_originals(rows) == {"Game", "Other"}
        self.fetch.return_value = None
        cache.enrich(self.records)
        assert self._cache().pending_originals(rows) == {"Other"}
        self.members = self.members.with_columns(
            page_revision=pl.Series([12, 22]),
            page_is_redirect=pl.Series([0, 1]),
        )
        assert self._cache().pending_originals(rows) == {"Game"}
        self.members = self.members.with_columns(
            page_deleted=pl.Series([1, 0])
        )
        assert not self._cache().pending_originals(rows)

    def test_ranked_original_retries_empty_once_per_quarter(self) -> None:
        """Respect deadlines and give other ranked articles a turn."""
        self.fetch.return_value = None
        self._cache().enrich(self.records, ranked=["Game"])
        self.fetch.reset_mock()
        self._cache(hours=0.1).enrich(self.records, ranked=["Game"])
        self.fetch.assert_not_called()
        rows = [*self.records, {"title": "Other"}]
        self.fetch.return_value = "恢复。"
        with patch("data.caching.extracts._MAX_REQUESTS", 1):
            first = self._cache(hours=0.25).enrich(
                rows, ranked=["Game", "Other"]
            )
            assert first[0]["extract_zh"] is None
            assert first[1]["extract_zh"] == "恢复。"
            second = self._cache(hours=0.5).enrich(
                rows, ranked=["Game", "Other"]
            )
            assert second[0]["extract_zh"] == "恢复。"
            assert second[1] == first[1]
        assert self.fetch.call_args_list == [
            call("Other", "zh", 2, 22),
            call("Game", "zh", 1, 11),
        ]

    def test_only_partial_empty_variants_retry_after_a_day(self) -> None:
        """Retry an empty script only when its own article has text."""
        records = [*self.records, {"title": "Other"}]
        self.fetch.side_effect = [
            "原文。",
            None,
            None,
            None,
            "臺灣。",
            "香港。",
            *([None] * 4),
        ]
        first = self._cache().enrich(records)
        assert first[0]["extract"] is None
        assert first[0]["extract_zh"] == "原文。"
        self.fetch.reset_mock()
        self.fetch.side_effect = None
        self.fetch.return_value = None
        assert self._cache(hours=23.75).enrich(records) == first
        self.fetch.assert_not_called()
        with patch("data.caching.extracts._MAX_REQUESTS", 2):
            assert self._cache(hours=24).enrich(records) == first
        assert self.fetch.call_args_list == [
            call("Other", "zh", 2, 22),
            call("Game", "zh-hans", 1, 11),
        ]
        self.fetch.return_value = "新介紹。"
        refreshed = self._cache(hours=24.25).enrich(records)
        assert refreshed[0]["extract_hant"] == "新介紹。"
        assert refreshed[0]["extract"] is None
        assert refreshed[1] == first[1]
        assert self._cache(hours=47.75).enrich(records) == refreshed
        self.fetch.return_value = "新介绍。"
        assert (
            self._cache(hours=48).enrich(records)[0]["extract"] == "新介绍。"
        )
        assert self.fetch.call_args_list == [
            call("Other", "zh", 2, 22),
            call("Game", "zh-hans", 1, 11),
            call("Game", "zh-hant", 1, 11),
            call("Other", "zh", 2, 22),
            call("Game", "zh-hans", 1, 11),
        ]

    def test_original_variant_reuses_cached_scripts(self) -> None:
        """Fetch only original text from a two-script cache."""
        cache = self._cache()
        saved = cache.enrich(self.records)[0]
        cache.save()
        self._write(
            pl.read_parquet(self.path).filter(pl.col("variant") != "zh"),
        )
        self.fetch.reset_mock()
        self.fetch.return_value = "原文游戏與音樂。"
        refreshed = self._cache(hours=1).enrich(self.records)[0]
        self.fetch.assert_called_once_with("Game", "zh", 1, 11)
        assert refreshed["extract"] == saved["extract"]
        assert refreshed["extract_hant"] == saved["extract_hant"]
        assert refreshed["extract_zh"] == "原文游戏與音樂。"

    def test_changed_heads_never_inherit_text_on_error(self) -> None:
        """Retry on the next quarter and drop obsolete extracts."""
        first = self._cache().enrich(self.records)
        self.members = self.members.with_columns(
            page_revision=pl.Series([12, 22])
        )
        self.fetch.side_effect = OSError("offline")
        retry = self._cache(hours=0.25)
        assert retry.enrich(self.records)[0]["extract"] is None
        assert retry.enrich(self.records)[0]["extract"] is None
        retry.save()
        assert (
            self._cache(hours=0.4).enrich(self.records)[0]["extract"] is None
        )
        assert self.fetch.call_count == 10
        self.fetch.side_effect = None
        assert self._cache(hours=0.5).enrich(self.records) == first
        assert self.fetch.call_count == 15

    def test_initial_failures_persist_unavailable_text(self) -> None:
        """Keep initial failures null and throttle retries."""
        self.fetch.side_effect = ValueError("bad response")
        cache = self._cache()
        assert cache.enrich(self.records)[0]["extract"] is None
        cache.save()
        assert (
            self._cache(hours=0.1).enrich(self.records)[0]["extract"] is None
        )
        assert self.fetch.call_count == 5

    def test_changed_or_absent_contract_refreshes_matching_schema(
        self,
    ) -> None:
        """Refresh intros when an unchanged schema has old semantics."""
        cache = self._cache()
        cache.enrich(self.records)
        cache.save()
        frame = pl.read_parquet(self.path)
        self._write(frame, "article-extracts:1")
        self.fetch.reset_mock()
        self.fetch.return_value = "Fresh introduction."
        assert (
            self._cache().enrich(self.records)[0]["extract"]
            == "Fresh introduction."
        )
        assert self.fetch.call_count == 5
        frame.write_parquet(self.path)
        self.fetch.reset_mock()
        refreshed = self._cache()
        assert (
            refreshed.enrich(self.records)[0]["extract"]
            == "Fresh introduction."
        )
        assert self.fetch.call_count == 5
        refreshed.save()
        self.fetch.reset_mock()
        assert (
            self._cache().enrich(self.records)[0]["extract"]
            == "Fresh introduction."
        )
        self.fetch.assert_not_called()

    def test_long_and_markup_bearing_leads_stay_bounded_plain_text(
        self,
    ) -> None:
        """Bound leads without parsing or executing strings as HTML."""
        self.fetch.return_value = "<script>text</script> " + "中文" * 400
        row = self._cache().enrich(self.records)[0]
        assert isinstance(row["extract"], str)
        assert row["extract"].startswith("<script>text</script>")
        assert len(row["extract"]) == 361
        assert row["extract"].endswith("…")

    def test_malformed_and_symlinked_caches_rebuild_safely(self) -> None:
        """Ignore bad schemas and do not replace a symlink's target."""
        pl.DataFrame({"unexpected": [1]}).write_parquet(self.path)
        cache = self._cache()
        assert cache.enrich(self.records)[0]["extract"]
        cache.save()
        target = self.path.with_name("original.parquet")
        self.path.rename(target)
        before = target.read_bytes()
        self.path.symlink_to(target)
        cache = self._cache()
        cache.enrich(self.records)
        cache.save()
        assert self.path.is_symlink()
        assert target.read_bytes() == before

    def test_cache_write_failure_does_not_lose_in_memory_results(self) -> None:
        """Keep current report text when optional persistence fails."""
        cache = self._cache()
        with patch.object(
            pl.DataFrame,
            "write_parquet",
            side_effect=OSError("full"),
        ):
            saved = cache.enrich(self.records)
            cache.save()
        assert cache.enrich(self.records) == saved
        assert self.fetch.call_count == 5

    def test_one_failure_does_not_discard_other_article_text(self) -> None:
        """Retain successful articles despite another failed request."""
        self.fetch.side_effect = [
            OSError("offline"),
            "Other article.",
            *[OSError("offline") for _ in range(4)],
            *(["Other article."] * 4),
        ]
        cache = self._cache()
        records = [*self.records, {"title": "Other"}]
        enriched = cache.enrich(records)
        assert enriched[0]["extract"] is None
        assert enriched[0]["extract_zh"] is None
        assert enriched[1]["extract"] == "Other article."
        assert enriched[1]["extract_zh"] == "Other article."
        cache.save()
        assert self._cache(hours=0.1).enrich(records) == enriched
        assert self.fetch.call_count == 10

    def test_future_or_invalid_cache_metadata_forces_a_fresh_read(
        self,
    ) -> None:
        """Reject future and inconsistent cached observations."""
        cache = self._cache()
        cache.enrich(self.records)
        cache.save()
        original = pl.read_parquet(self.path)
        for changes in (
            {"attempted_at": int(self.clock.timestamp()) + 1},
            {"observed_at": None, "extract": "Impossible text"},
            {"used_at": None},
            {"extract": "Bad\x00Text"},
        ):
            with self.subTest(changes=changes):
                self._write(
                    original.with_columns(
                        pl.lit(value, dtype=original.schema[key]).alias(key)
                        for key, value in changes.items()
                    ),
                )
                self.fetch.reset_mock()
                self._cache().enrich(self.records)
                assert self.fetch.call_args_list == [
                    call("Game", "zh", 1, 11),
                    call("Game", "zh-hans", 1, 11),
                    call("Game", "zh-hant", 1, 11),
                    call("Game", "zh-tw", 1, 11),
                    call("Game", "zh-hk", 1, 11),
                ]

    def test_scripts_have_separate_cached_text_and_failure_state(self) -> None:
        """Retain each script independently without local conversion."""
        self.fetch.side_effect = lambda _title, variant, _page, _revision: {
            "zh-hans": "游戏与音乐。",
            "zh-hant": "遊戲與音樂。",
            "zh": "原文游戏與音樂。",
            "zh-tw": "臺灣遊戲與音樂。",
            "zh-hk": "香港遊戲與音樂。",
        }[variant]
        cache = self._cache()
        first = cache.enrich(self.records)[0]
        assert first["extract"] == "游戏与音乐。"
        assert first["extract_hant"] == "遊戲與音樂。"
        assert first["extract_zh"] == "原文游戏與音樂。"
        assert first["extract_tw"] == "臺灣遊戲與音樂。"
        assert first["extract_hk"] == "香港遊戲與音樂。"
        cache.save()
        self.members = self.members.with_columns(
            page_touched=pl.lit(self.clock + dt.timedelta(hours=1))
        )
        self.fetch.side_effect = [
            OSError("original offline"),
            OSError("simplified offline"),
            "更新的遊戲與音樂。",
            OSError("Taiwan offline"),
            OSError("Hong Kong offline"),
        ]
        refreshed = self._cache(hours=24).enrich(self.records)[0]
        assert refreshed["extract"] is None
        assert refreshed["extract_hant"] == "更新的遊戲與音樂。"
        assert refreshed["extract_zh"] is None
        self.fetch.reset_mock()
        self.fetch.side_effect = None
        self._cache(hours=24.25).enrich(self.records)
        assert self.fetch.call_count == 4
        assert all(
            call.args[1] != "zh-hant" for call in self.fetch.call_args_list
        )

    def test_unused_observations_expire_and_no_records_make_no_requests(
        self,
    ) -> None:
        """Bound retention and avoid requests for empty lists."""
        cache = self._cache()
        assert cache.enrich([]) == []
        self.fetch.assert_not_called()
        cache.enrich(self.records)
        cache.save()
        self._cache(hours=24 * 31).save()
        assert pl.read_parquet(self.path).is_empty()

    def test_visibility_removal_and_restoration(self) -> None:
        """Prune hidden or unverified data before presentation."""
        visible = self.members
        for column, value in (
            ("page_deleted", 1),
            ("page_deleted", 9),
            ("page_deleted", None),
            ("page_is_redirect", 1),
            ("page_revision", 0),
            ("page_id", None),
            ("page_touched", None),
        ):
            with self.subTest(column=column, value=value):
                self.members = visible
                self.fetch.reset_mock()
                assert self._cache().enrich(self.records)[0]["extract"]
                assert self.fetch.call_count == 5
                self.members = visible.with_columns(
                    pl.lit(value, dtype=visible.schema[column]).alias(column)
                )
                hidden = self._cache(hours=0.25)
                assert hidden.enrich(self.records)[0]["extract"] is None
                hidden.save()
                assert pl.read_parquet(self.path).is_empty()
                assert self.fetch.call_count == 5

    def test_only_changed_subject_is_refetched(self) -> None:
        """Reuse adjacent identities through edits and restarts."""
        records = [*self.records, {"title": "Other"}]
        first = self._cache().enrich(records)
        saved_at = self.path.stat().st_mtime_ns
        self.fetch.reset_mock()
        same = self._cache(hours=0.25)
        assert same.enrich(records) == first
        same.save()
        self.fetch.assert_not_called()
        assert self.path.stat().st_mtime_ns == saved_at
        self.members = self.members.with_columns(
            page_touched=pl.Series([
                self.clock,
                self.clock + dt.timedelta(minutes=17),
            ])
        )
        self._cache(hours=0.5).enrich(records)
        assert [call.args[0] for call in self.fetch.call_args_list] == [
            "Other"
        ] * 5


class TestExtractBudget(ExtractFixture):
    """Check request limits across repeated calls and restarts."""

    def test_deadline_checkpoints_completed_variants(self) -> None:
        """Save partial progress before the next worker resumes."""
        partial = self._cache(should_yield=lambda: self.fetch.call_count >= 2)
        row = partial.enrich(self.records)[0]
        assert row["extract"]
        assert row["extract_zh"]
        assert row["extract_hant"] is None
        assert pl.read_parquet(self.path).height == 2
        complete = self._cache(hours=0.25).enrich(self.records)[0]
        assert complete["extract_hant"] == row["extract"]
        assert self.fetch.call_count == 5

    def test_optional_pass_has_a_cumulative_time_budget(self) -> None:
        """Slow calls stop further requests across all reports."""
        with patch("data.caching.extracts.monotonic", side_effect=[10, 72]):
            partial = self._cache()
            assert partial.enrich(self.records)[0]["extract_zh"]
            assert partial.enrich([{"title": "Other"}])[0]["extract"] is None
        self.fetch.assert_called_once_with("Game", "zh", 1, 11)

    def test_retry_after_survives_restart(self) -> None:
        """Pause every script and article through a server throttle."""
        blocked = RetryLaterError("1800")
        blocked.retry_at = int(self.clock.timestamp()) + 1800
        self.fetch.side_effect = blocked
        assert self._cache().enrich(self.records)[0]["extract"] is None
        self.fetch.side_effect = None
        assert (
            self._cache(hours=0.25).enrich([{"title": "Other"}])[0]["extract"]
            is None
        )
        assert self.fetch.call_count == 1
        assert self._cache(hours=0.5).enrich(self.records)[0]["extract"]
        assert self.fetch.call_count == 6
