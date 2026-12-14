"""Exercise English nomination and listing evidence across refreshes."""

# Synthetic page IDs and exception assertions express the test cases.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import enwiki
from data.articles import enwiki_listing_dates as store
from data.revisions import RevisionStore
from shared.project_base import (
    ALIASES_SCHEMA,
    CATEGORY_SCHEMA,
    MEMBER_SCHEMA,
    ProjectBase,
)
from shared.sources.cycle import source_cycle
from shared.sources.quarry import Replica
from shared.sources.quarry.heads import revision_heads
from shared.sources.revisions import revision_text_cache
from tasks.enwiki import quality_listing_dates, reviews, talks

_STAMP = dt.datetime(2026, 9, 8, tzinfo=dt.UTC)
_TEXTS = {
    201: (101, "{{GA|5 September 2026}}"),
    202: (102, "{{GA nominee|6 September 2026}}"),
    203: (102, "{{GA nominee|7 September 2026}}"),
    204: (102, "{{Featured article candidates|Arcade/archive2}}"),
}


def _source(head: int = 202, *, hidden: bool = False) -> ProjectBase:
    """Return a single synthetic English project capture."""
    members = pl.DataFrame(
        [
            {
                "page_id": page,
                "page_namespace": 0,
                "page_title": f"Example_{page}",
                "talk_page_id": page + 100,
                "talk_revision": revision,
                "talk_deleted": int(hidden),
                "talk_rev_timestamp": _STAMP,
                "talk_parent_id": 0,
                "talk_is_redirect": 0,
            }
            for page, revision in ((1, 201), (2, head))
        ],
        schema=MEMBER_SCHEMA,
    )
    aliases = pl.DataFrame(
        [
            (name, name, identifier, name, identifier)
            for identifier, name in enumerate(
                (
                    "GA",
                    "Article_history",
                    "GA_nominee",
                    "Featured_article_candidates",
                ),
                start=1,
            )
        ],
        orient="row",
        schema=ALIASES_SCHEMA,
    )
    return ProjectBase(
        _STAMP,
        members,
        pl.DataFrame(schema=CATEGORY_SCHEMA),
        aliases=aliases,
    )


def _response(*, revids: list[int], **_params: object) -> Mock:
    """Return exact API response records for the requested IDs."""
    pages = []
    for revision in revids:
        page, text = _TEXTS[revision]
        pages.append({
            "pageid": page,
            "title": f"Talk:Example {page - 100}",
            "revisions": [
                {
                    "revid": revision,
                    "timestamp": _STAMP.isoformat(),
                    "sha1": hashlib.sha1(
                        text.encode(), usedforsecurity=False
                    ).hexdigest(),
                    "parentid": 0,
                    "slots": {"main": {"content": text}},
                }
            ],
        })
    return Mock(submit=Mock(return_value={"query": {"pages": pages}}))


class EnglishTalkCacheTests(TestCase):
    """Use captured identities and the shared revision archive."""

    def setUp(self) -> None:
        """Prepare separate production-like archives for each test."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.site = OfflineSite("en", "wikipedia")
        self.api = self.enterContext(
            patch.object(
                self.site, "simple_request", create=True, side_effect=_response
            )
        )
        self.enterContext(
            patch.object(reviews.pywikibot, "Site", return_value=self.site)
        )
        self.enterContext(
            patch.object(
                Replica, "query", side_effect=AssertionError("Extra SQL")
            )
        )

    def _collect(
        self, base: ProjectBase, *, daily: ProjectBase | None = None
    ) -> tuple[dt.date | None, dt.date | None]:
        """Return promotion and nomination dates for one pass."""
        captured = (daily or base).members.rename({
            "talk_revision": "talk_page_rev"
        })
        with (
            source_cycle(base_reader=lambda _wiki: base),
            revision_heads(lambda _wiki: base),
            revision_text_cache(
                None,
                factory=lambda wiki: RevisionStore(
                    self.root / "data/revisions" / wiki, wiki=wiki
                ),
            ),
        ):
            listing = quality_listing_dates.listing_dates(
                pl.DataFrame({"page_id": [1], "en_class": ["GA"]}),
                site=self.site,
                talk_observations=captured,
            )
            nomination = reviews.review_dates(
                pl.DataFrame({
                    "page_id": [2],
                    "en_reviews": [
                        "FAC" if captured["talk_page_rev"][1] == 204 else "GAN"
                    ],
                }),
                talk_observations=captured,
            )
        return listing.item(0, "quality_date"), nomination.item(
            0, "review_date"
        )

    def test_selected_revisions_survive_restart_and_parser_changes(
        self,
    ) -> None:
        """Reuse text across parser changes and fetch each head once."""
        expected = dt.date(2026, 9, 5), dt.date(2026, 9, 6)
        assert self._collect(_source()) == expected
        with (
            patch.object(reviews, "extract_review_start") as parse,
            patch.object(enwiki, "save_reviews") as write,
        ):
            assert self._collect(_source()) == expected
            parse.assert_not_called()
            write.assert_not_called()
        with patch.object(reviews, "_PARSER", "enwiki-review-start:2"):
            assert self._collect(_source()) == expected
        assert self._collect(_source(203)) == (
            expected[0],
            dt.date(2026, 9, 7),
        )
        assert [call.kwargs["revids"] for call in self.api.call_args_list] == [
            [201],
            [202],
            [203],
        ]
        assert enwiki.read_reviews()["oldid"].to_list() == [203]
        assert not (self.root / "data/raw").exists()

    def test_empty_review_cohort_replaces_invalid_evidence_once(self) -> None:
        """Recover a damaged selection even after all reviews close."""
        self._collect(_source())
        invalid = enwiki.read_reviews().with_columns(
            pl.lit("GAR").alias("en_reviews")
        )
        enwiki.REVIEWS.write(enwiki.review_path(), invalid)
        self.api.reset_mock()
        pages = invalid.select("page_id", "en_reviews").clear()
        with self.assertLogs(reviews.__name__, level="WARNING"):
            reviews.review_dates(pages, talk_observations=pl.DataFrame())
        assert enwiki.read_reviews().is_empty()
        with patch.object(enwiki, "save_reviews") as write:
            reviews.review_dates(pages, talk_observations=pl.DataFrame())
            write.assert_not_called()
        self.api.assert_not_called()

    def test_current_restrictions_override_public_daily_evidence(self) -> None:
        """Withdraw daily facts upon a later visibility restriction."""
        self._collect(_source())
        self.api.reset_mock()
        assert self._collect(_source(hidden=True), daily=_source()) == (
            None,
            None,
        )
        assert store.load().is_empty()
        assert enwiki.read_reviews().is_empty()
        self.api.assert_not_called()

    def test_historical_withdrawal_targets_only_the_restricted_fact(
        self,
    ) -> None:
        """Retain unrelated talk evidence during a history repair."""
        self._collect(_source())
        store.invalidate(self.root, {202: 102})
        assert enwiki.read_reviews().is_empty()
        assert store.load()["oldid"].to_list() == [201]
        store.invalidate(self.root, {201: 101})
        assert store.load().is_empty()

    def test_retry_missing_nomination_subpage_without_reparsing(self) -> None:
        """Resolve a late FAC subpage once while reusing the notice."""
        source = "Wikipedia:Featured article candidates/Arcade/archive2"
        times = pl.DataFrame({"full_title": [source], "created_at": [_STAMP]})
        with patch.object(
            reviews,
            "page_creation_metadata",
            side_effect=[times.clear(), times],
        ) as created:
            assert self._collect(_source(204))[1] is None
            with patch.object(reviews, "extract_review_start") as parse:
                assert self._collect(_source(204))[1] == _STAMP.date()
                assert self._collect(_source(204))[1] == _STAMP.date()
                parse.assert_not_called()
            assert [call.args[1] for call in created.call_args_list] == [
                [source],
                [source],
            ]

    def test_reject_reassigned_revision(self) -> None:
        """Reject an API body owned by another talk page."""
        with self.assertRaisesRegex(ValueError, "differs"):
            list(talks.read_talk_pages(self.site, {102: 201}))
