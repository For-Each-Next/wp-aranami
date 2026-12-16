"""Check recovery and dynamic reads after revision restrictions."""

# Share the existing schema fixture and unittest assertions.
# ruff: file-ignore[import-private-name, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from test_dashboard_storage import _document, localized_discussions

from data import project_base, revision_invalidations
from data.caching import dashboard_visibility
from data.caching.extracts import ExtractCache
from data.revisions import RevisionStore
from data.website import save_snapshot, validate_dashboard_snapshot
from shared.support.files import file_identity

_NOW = dt.datetime(2026, 11, 2, 14, tzinfo=dt.UTC)
_WIKI = "https://zh.wikipedia.org/wiki/"


def _review(title: str) -> dict:
    """Return a public nomination with a verified introduction."""
    return {
        "title": title,
        "url": _WIKI + title.replace(" ", "_"),
        "review_type": "fac",
        "review_url": _WIKI + "Wikipedia:FAC#Fixture",
        "started_at": _NOW.isoformat(),
        "extract": f"{title} 简。",
        "extract_zh": f"{title} 原。",
        "extract_hant": f"{title} 繁。",
        "extract_tw": f"{title} 臺。",
        "extract_hk": f"{title} 港。",
    }


class TestDashboardVisibility(TestCase):
    """Make decisions from one pinned selection and local evidence."""

    def setUp(self) -> None:
        """Select two articles and their public talk heads."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.runtime / "data/parsed/dashboard.json"
        self.projection = (
            self.runtime / "cache/zhwiki-dashboard-visibility.json"
        )
        self.members = pl.DataFrame({
            "page_title": ["Game", "Other_Game"],
            "page_id": [1, 2],
            "page_revision": [11, 22],
            "page_namespace": [0, 0],
            "page_touched": [_NOW, _NOW],
            "page_is_redirect": [0, 0],
            "page_deleted": [0, 0],
            "talk_page_id": [3, 4],
            "talk_revision": [33, 44],
            "talk_deleted": [0, 0],
        })
        self.selection = self.enterContext(
            patch.object(
                project_base,
                "project_members",
                return_value=(_NOW, self.members),
            )
        )
        self.store = RevisionStore.local(self.runtime, "zhwiki")
        self.snapshot = _document(_NOW.isoformat())
        for report in self.snapshot["reports"].values():
            report.update(
                last_success_at=_NOW.isoformat(),
                last_attempt_at=_NOW.isoformat(),
            )
        self.snapshot["reviews"] = {
            "items": [_review("Game"), _review("Other Game")],
        }
        self.save()

    def save(self) -> None:
        """Install one valid dashboard and pin the selected file."""
        assert validate_dashboard_snapshot(self.snapshot)
        save_snapshot(self.path, self.snapshot)
        self.identity = file_identity(self.path)

    def prepare(self) -> dict:
        """Return the background worker's filtered observation."""
        return dashboard_visibility.prepare(
            self.runtime,
            self.snapshot,
            cycle=_NOW,
            dashboard_identity=self.identity,
            expected_epoch=revision_invalidations.restriction_identity(
                self.runtime
            ),
        )

    def read(self) -> dict:
        """Return the same observation through HTTP's file-only path."""
        with patch.object(
            RevisionStore, "for_wiki", side_effect=AssertionError
        ):
            return dashboard_visibility.apply(
                self.runtime, self.snapshot, dashboard_identity=self.identity
            )

    def test_cold_start_and_missing_coverage(self) -> None:
        """Respect unarchived public heads and skip redundant writes."""
        assert self.read() == self.prepare() == self.snapshot
        self.selection.assert_not_called()
        assert not self.projection.exists()
        RevisionStore.local(self.runtime, "enwiki").unavailable(
            11, queue=False
        )
        revision_invalidations.notify(self.runtime)
        assert self.prepare() == self.read() == self.snapshot
        identity = file_identity(self.projection)
        assert self.prepare() == self.snapshot
        assert file_identity(self.projection) == identity
        assert "Game" not in self.projection.read_text()

    def test_withdrawn_article_and_talk_are_independent(self) -> None:
        """Clear all variants but keep public nominations and links."""
        reviews = self.snapshot["reviews"]
        reviews["items"].append({
            **_review("Other Game"),
            "review_type": "acc",
        })
        topic = localized_discussions()["discussions"][0]
        public = {**topic, "source_revision": 33}
        reviews["discussions"] = [public, {**topic, "source_revision": 44}]
        self.save()
        self.store.unavailable(11, queue=False)
        self.store.unavailable(44, queue=False)
        revision_invalidations.notify(self.runtime)
        projected = self.prepare()
        assert projected == self.read()
        assert validate_dashboard_snapshot(projected)
        assert projected["reviews"]["discussions"] == [public]
        first, second = projected["reviews"]["items"]
        assert first["title"] == "Game"
        assert all(
            value is None
            for key, value in first.items()
            if key.startswith("extract")
        )
        assert second == _review("Other Game")
        assert reviews["items"][0] == _review("Game")

    def test_transfer_damaged_sidecar_and_misaligned_observation(self) -> None:
        """Reject a different cycle or changed owner."""
        revision_invalidations.notify(self.runtime)
        with patch.object(
            RevisionStore,
            "metadata_many",
            return_value={11: {"status": "available", "page_id": 999}},
        ):
            first, second = self.prepare()["reviews"]["items"]
            assert first["extract"] is None
            assert second["extract"] == "Other Game 简。"
        damaged = self.store.path(22, "json")
        damaged.parent.mkdir(parents=True)
        damaged.write_text("{")
        assert self.prepare()["reviews"]["items"][1]["extract"] is None
        self.selection.return_value = (
            _NOW + dt.timedelta(minutes=15),
            self.members,
        )
        assert self.prepare()["reviews"]["items"][0]["extract"] is None

    def test_stale_section_cannot_claim_a_new_head(self) -> None:
        """Check each report's observation before matching by title."""
        self.snapshot["reports"]["reviews"]["last_success_at"] = (
            _NOW - dt.timedelta(minutes=15)
        ).isoformat()
        self.save()
        revision_invalidations.notify(self.runtime)
        first, second = self.prepare()["reviews"]["items"]
        assert first["extract"] is None
        assert second["extract_zh"] is None

    def test_ranking_publication_requires_current_visible_heads(self) -> None:
        """Do not copy obsolete traffic excerpts across a refresh."""
        self.snapshot["pageviews"] = {
            "items": [{"title": "Game", "rank": 1, "extract": "Obsolete."}]
        }
        cache = ExtractCache(
            self.path.parent / "pageview-extracts",
            _NOW,
            lambda *_: "Current.",
            membership=self.members.with_columns(
                full_title=pl.col("page_title").str.replace_all("_", " ")
            ),
        )
        cache.enrich(self.snapshot["pageviews"]["items"])

        def cards() -> list[dict] | None:
            """Return the publisher's selected traffic cards."""
            return dashboard_visibility.ranking_cards(
                self.runtime, self.snapshot, cycle=_NOW, observed=_NOW
            )

        current = cards()
        assert current
        assert current[0]["extract"] == "Current."
        for change in (
            {"page_revision": 51},
            {"page_id": 17},
            {"page_touched": _NOW + dt.timedelta(seconds=1)},
        ):
            with self.subTest(change=change):
                self.selection.return_value = (
                    _NOW,
                    self.members.with_columns(**change),
                )
                assert cards() is None
        for change in ({"page_deleted": 1}, {"page_is_redirect": 1}):
            with self.subTest(change=change):
                self.selection.return_value = (
                    _NOW,
                    self.members.with_columns(**change),
                )
                redacted = cards()
                assert redacted
                [card] = redacted
                assert card["extract"] is None
                assert card["extract_zh"] is None
                assert card["rank"] == 1
        self.selection.return_value = (
            _NOW + dt.timedelta(minutes=15),
            self.members,
        )
        with self.assertRaisesRegex(ValueError, "same project observation"):
            cards()

    def test_annual_chart_uses_only_verified_creation_month(self) -> None:
        """Pin a chart to the earliest edit of this public head."""
        rows = [
            {
                "title": "Game",
                "url": _WIKI + "Game",
                "rank": 1,
                "views": 500,
                "yearly": {"date": "2025", "views": 18_000, "site_rank": 1},
                "creation_month": "2014-01",
            }
        ]
        self.snapshot["pageviews"] = {
            "date": "2026-11-01",
            "previous_month": "2026-10",
            "limit": 12,
            "scope": "site_top_1000",
            "items": rows,
            "source_url": "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/zh.wikipedia.org/all-access/2026/11/01",
        }
        cache = ExtractCache(
            self.path.parent / "pageview-extracts",
            _NOW,
            lambda *_: "Verified.",
            membership=self.members.with_columns(
                full_title=pl.col("page_title").str.replace_all("_", " ")
            ),
        )
        cache.enrich(rows)

        def cards() -> list[dict]:
            """Return verified cards with the current history."""
            selected = dashboard_visibility.ranking_cards(
                self.runtime, self.snapshot, cycle=_NOW, observed=_NOW
            )
            assert selected
            return selected

        assert "creation_month" not in cards()[0]
        history = pl.DataFrame({
            "page_id": [1, 1],
            "first_edit": [_NOW.replace(year=2025), _NOW.replace(year=2023)],
        })
        with patch(
            "data.articles.revision_timeline.edit_years",
            return_value=history,
        ) as edits:
            selected = cards()
            assert edits.call_args.args[1].to_dicts() == [
                {"page_id": 1, "head": 11}
            ]
            assert selected[0]["creation_month"] == "2023-11"
            self.snapshot["pageviews"]["items"] = selected
            self.save()
            self.store.unavailable(11, queue=False)
            revision_invalidations.notify(self.runtime)
            projected = self.prepare()
            assert projected == self.read()
            [hidden] = projected["pageviews"]["items"]
            assert "creation_month" not in hidden
            assert hidden["yearly"] == rows[0]["yearly"]
            edits.return_value = history.with_columns(first_edit=pl.lit(_NOW))
            assert "creation_month" not in cards()[0]
            edits.side_effect = ValueError("damaged timeline")
            with self.assertLogs(
                "data.caching.dashboard_visibility", level="WARNING"
            ):
                assert "creation_month" not in cards()[0]
        assert rows[0]["creation_month"] == "2014-01"

    def test_every_public_rank_requires_a_verified_original(self) -> None:
        """Check both caches and wait for the last missing article."""
        rows = []
        self.snapshot["pageviews"] = {"items": rows}

        def cards() -> list[dict] | None:
            """Return the selected ranking without a network read."""
            return dashboard_visibility.ranking_cards(
                self.runtime, self.snapshot, cycle=_NOW, observed=_NOW
            )

        assert cards() == []
        self.selection.assert_not_called()
        rows.extend([
            {"title": "Game", "rank": 1, "extract_zh": "Obsolete."},
            {"title": "Other Game", "rank": 2},
        ])
        assert cards() is None
        members = self.members.with_columns(
            full_title=pl.col("page_title").str.replace_all("_", " ")
        )
        hourly = ExtractCache(
            self.path.parent / "pageview-extracts",
            _NOW,
            lambda title, variant, *_: (
                None
                if title == "Other Game" and variant == "zh"
                else "Verified."
            ),
            membership=members,
        )
        assert hourly.enrich(rows)[1]["extract"] == "Verified."
        assert cards() is None
        with patch("data.caching.extracts._MAX_REQUESTS", 1):
            live = ExtractCache(
                self.path.parent / "article-extracts",
                _NOW,
                lambda *_: "New.",
                membership=members,
            )
            live.enrich(rows[1:])
        ready = cards()
        assert ready
        assert [row["extract_zh"] for row in ready] == ["Verified.", "New."]
        assert ready[1]["extract"] == "Verified."
        assert rows[0]["extract_zh"] == "Obsolete."

    def test_historical_sources_require_verified_evidence(self) -> None:
        """Respect independent ranking dates and permanent links."""
        articles = [
            {
                "title": title,
                "url": _WIKI + title.replace(" ", "_"),
                "rank": rank,
                "views": 500,
            }
            for rank, title in enumerate(("Game", "Other Game"), 1)
        ]
        cache = ExtractCache(
            self.path.parent / "pageview-extracts",
            _NOW,
            lambda *_: "Verified.",
            membership=self.members.with_columns(
                full_title=pl.col("page_title").str.replace_all("_", " ")
            ),
        )
        rows = cache.enrich(articles)
        rows[0]["extract"] = "Old text."
        self.snapshot["pageviews"] = {
            "date": "2026-11-01",
            "limit": 12,
            "scope": "site_top_1000",
            "items": rows,
            "source_url": "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/zh.wikipedia.org/all-access/2026/11/01",
        }
        self.snapshot["reviews"]["closed_items"] = [
            {
                **_review("Game"),
                "result": "passed",
                "closed_at": _NOW.isoformat(),
                "source_url": _WIKI + "Special:PermanentLink/66#Game",
            },
        ]
        self.save()
        self.store.unavailable(66, queue=False)
        revision_invalidations.notify(self.runtime)
        result = self.prepare()
        assert result == self.read()
        assert validate_dashboard_snapshot(result)
        assert result["reviews"]["closed_items"] == []
        first, second = result["pageviews"]["items"]
        assert first["views"] == articles[0]["views"]
        assert first["extract_zh"] is None
        assert second == rows[1]
        cache.path.rename(self.path.parent / "article-extracts")
        assert self.prepare() == result
        self.selection.return_value = (
            _NOW,
            self.members.with_columns(
                page_touched=pl.lit(_NOW + dt.timedelta(seconds=1))
            ),
        )
        assert self.prepare()["pageviews"]["items"][1]["extract"] is None

    def test_project_evidence_and_archive_failure(self) -> None:
        """Retain links and dates through source and archive outages."""
        cards = [
            {**row, "date": "2026-11-02"}
            for row in self.snapshot["reviews"]["items"]
        ]
        self.snapshot["reports"]["news_history"]["period"] = self.snapshot[
            "period"
        ]
        self.snapshot["homepage"].update(news=cards, history=[])
        self.snapshot["homepage_forecasts"] = {
            "history": [
                {**cards[0], "date": "2026-11-03", "date_kind": "scheduled"}
            ]
        }
        self.save()
        revision_invalidations.notify(self.runtime)
        self.selection.return_value = (
            _NOW,
            self.members.with_columns(page_deleted=pl.Series([1, 4])),
        )
        projected = self.prepare()
        assert projected == self.read()
        first, second = projected["homepage"]["news"]
        assert first["extract"] is None
        assert second == cards[1]
        assert (
            projected["homepage_forecasts"]["history"][0]["extract_tw"] is None
        )
        with (
            patch.object(RevisionStore, "metadata_many", side_effect=OSError),
            self.assertLogs(dashboard_visibility.__name__, level="WARNING"),
        ):
            limited = self.prepare()
        assert limited == self.read()
        assert limited["homepage"]["news"][1]["date"] == "2026-11-02"
        assert limited["homepage"]["news"][1]["extract"] is None
        assert limited["reviews"]["items"] == []
        assert self.prepare() == self.read() == projected

    def test_restricted_blurb_withdraws_only_its_slot(self) -> None:
        """Remove an unavailable assignment and retain its neighbor."""
        self.snapshot["reports"]["recognized"]["period"] = self.snapshot[
            "period"
        ]
        rows = [
            {
                "title": "Game",
                "url": _WIKI + "Game",
                "date": "2026-11-02",
                "kind": kind,
                "date_kind": "scheduled",
                "source_url": (
                    f"{_WIKI}Wikipedia:{name}/2026年11月2日?oldid={revision}"
                ),
            }
            for kind, name, revision in (
                ("fl", "典范条目", 77),
                ("ga", "优良条目", 88),
            )
        ]
        self.snapshot["homepage_forecasts"] = {"featured_schedule": rows}
        self.save()
        self.store.unavailable(88, queue=False)
        revision_invalidations.notify(self.runtime)
        assert self.read()["homepage_forecasts"]["featured_schedule"] == []
        projected = self.prepare()
        assert projected == self.read()
        assert projected["homepage_forecasts"]["featured_schedule"] == rows[:1]

    def test_restricted_news_source_withdraws_the_appearance(self) -> None:
        """Withdraw the card when the bulletin proof is unavailable."""
        self.snapshot["reports"]["news_history"]["period"] = self.snapshot[
            "period"
        ]
        row = {
            "title": "Game",
            "url": _WIKI + "Game",
            "date": "2026-11-02",
            "date_kind": "appearance",
            "source_title": "Template:Itn/Recentdeaths",
            "source_revision": 88,
        }
        self.snapshot["homepage"].update(news=[row], history=[])
        self.save()
        revision_invalidations.notify(self.runtime)
        assert self.read()["homepage"]["news"] == []
        assert self.prepare()["homepage"]["news"] == [row]
        self.store.unavailable(88, queue=False)
        revision_invalidations.notify(self.runtime)
        assert self.prepare()["homepage"]["news"] == []
        assert self.read()["homepage"]["news"] == []

    def test_itn_board_visibility_preserves_other_alerts(self) -> None:
        """Mask a withdrawn nomination board and signal missing data."""
        alert = {
            "page_id": 1,
            "title": "Game",
            "url": _WIKI + "Game",
            "kind": "substub",
            "discussion_url": None,
        }
        nomination = {
            **alert,
            "kind": "itnc",
            "started_on": "2026-11-01",
            "discussion_kind": "discussion",
            "discussion_url": _WIKI + "Wikipedia:新闻动态候选#Title",
            "source_revision_id": 99,
            "source_url": _WIKI + "Special:PermanentLink/99#Title",
            "candidate_status": "open",
            "recent_death": False,
        }
        self.snapshot["project_alerts"] = {"items": [alert, nomination]}
        self.save()
        revision_invalidations.notify(self.runtime)
        assert self.prepare() == self.snapshot
        self.store.unavailable(99, queue=False)
        revision_invalidations.notify(self.runtime)
        assert self.read()["project_alerts"]["itnc_unavailable"]
        assert self.prepare()["project_alerts"] == {
            "items": [alert],
            "itnc_unavailable": True,
        }
        assert self.read()["project_alerts"]["items"] == [alert]
        assert "itnc_unavailable" not in self.snapshot["project_alerts"]

    def test_alert_sources_and_tag_attribution(self) -> None:
        """Check alert evidence separately from the subject owner."""
        alert = {
            "page_id": 1,
            "title": "Game",
            "url": _WIKI + "Game",
            "kind": "merge",
            "source_revision_id": 44,
            "source_url": _WIKI + "Special:PermanentLink/44",
            "discussion_url": _WIKI + "Talk:Other_Game#Case",
        }
        tag = {
            **alert,
            "kind": "split",
            "tag_placement": {
                "revision_id": 11,
                "timestamp": _NOW.isoformat(),
                "editor": "Withdrawn",
            },
        }
        self.snapshot["project_alerts"] = {"items": [alert, tag]}
        self.save()
        revision_invalidations.notify(self.runtime)
        with patch.object(
            RevisionStore,
            "metadata_many",
            return_value={
                11: {
                    "status": "available",
                    "page_id": 1,
                    "hidden_fields": ["user"],
                },
                44: {"status": "available", "page_id": 4},
            },
        ):
            result = self.prepare()
        assert self.read() == result
        assert result["project_alerts"]["items"] == [alert]
        assert result["reviews"] == self.snapshot["reviews"]

    def test_stale_or_corrupt_projection_and_interrupted_validation(
        self,
    ) -> None:
        """Reject a different dashboard or restriction epoch."""
        revision_invalidations.notify(self.runtime)
        assert self.read()["reviews"]["items"] == []
        assert self.prepare() == self.snapshot
        self.projection.write_text("{}")
        assert self.read()["reviews"]["items"] == []
        assert self.projection.read_text() == "{}"
        assert self.prepare() == self.snapshot
        self.save()
        assert self.read()["reviews"]["items"] == []
        assert self.prepare() == self.snapshot
        revision_invalidations.notify(self.runtime)
        assert self.read()["reviews"]["items"] == []

        def withdraw(_: object) -> dict:
            revision_invalidations.notify(self.runtime)
            return {}

        with (
            patch.object(RevisionStore, "metadata_many", side_effect=withdraw),
            self.assertRaisesRegex(ValueError, "visibility changed"),
        ):
            self.prepare()
        assert self.read()["reviews"]["items"] == []
