"""Verify newsletter homepage lists reuse already saved sources."""

# The fixtures express exact UTC and source-identity boundaries.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import homepage_data
from data.caching.dashboard_visibility import withheld_bulletins
from data.newsletter.schema import (
    UPTRENDS_REPORT,
    UPTRENDS_TEMPLATE,
    valid_newsletter,
)
from data.revisions import RevisionStore
from newsletter.test_newsletter_data import Reader
from shared.newsletter import Issue
from shared.sources.wiki import WikiReader
from tasks.articles.history_archive import SCHEMA as ANNIVERSARY_SCHEMA
from tasks.zhwiki.newsletter.collection import collect_source_facts
from tasks.zhwiki.newsletter.homepage import (
    collect_newsletter_homepage,
    newsletter_news,
)
from updater.services.newsletter import render_issue

_NOW = dt.datetime(2026, 10, 4, 12, tzinfo=dt.UTC)
_ISSUE = Issue.parse("2027-01")


def _appearances() -> pl.DataFrame:
    """Prepare actual shared homepage records and an unrelated subject.

    Returns:
        A typed, source-backed appearance ledger.
    """
    return pl.DataFrame(
        [
            {
                "wiki": "zhwiki",
                "page_id": page,
                "title": title,
                "field": field,
                "source_kind": "homepage",
                "date": day,
                "source_title": "Daily source",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=10",
                "source_revision": 10,
                "source_timestamp": _NOW,
                "observed_at": _NOW,
                "entry": None,
                "article_revision": None,
                "link": None,
            }
            for page, title, field, day in (
                (1, "Game", "maindateFA", dt.date(2026, 10, 1)),
                (2, "List", "maindateFA", dt.date(2026, 10, 2)),
                (3, "Good", "maindateGA", dt.date(2026, 10, 3)),
                (4, "Outside", "maindateFA", dt.date(2026, 10, 3)),
            )
        ],
        schema=homepage_data.SCHEMA,
    )


def _anniversaries(*, gap: bool = False, empty: bool = False) -> pl.DataFrame:
    """Build already retained daily subject and source-revision records.

    Returns:
        Three completed days, optionally missing one coverage day.
    """
    return pl.DataFrame(
        [
            {
                "date": dt.date(2026, 10, day),
                "source_title": f"Wikipedia:历史上的今天/10月{day}日",
                "source_page_id": 100 + day,
                "revision_id": 200 + day,
                "target_title": f"Wikipedia:历史上的今天/10月{day}日",
                "target_page_id": 100 + day,
                "target_revision_id": 200 + day,
                "text": "saved source",
                "redirects": [],
                "observed_at": _NOW,
                "subjects": []
                if empty
                else [
                    {
                        "linked_title": "Old title",
                        "target_title": "Game",
                        "target_page_id": 1,
                    },
                ],
                "subjects_observed_at": _NOW,
            }
            for day in ((1, 3) if gap else (1, 2, 3))
        ],
        schema=ANNIVERSARY_SCHEMA,
    )


class NewsletterHomepageCollectionTests(TestCase):
    """Reuse complete shared history and keep missing facts unknown."""

    @staticmethod
    def collect(**kwargs: object) -> dict:
        """Project one quarter without allowing any reader operation.

        Returns:
            Detached actual homepage facts and their coverage.
        """
        return collect_newsletter_homepage(
            _ISSUE,
            through=_NOW.date(),
            members={"Game", "List", "Good"},
            member_ids={1, 2, 3},
            now=_NOW,
            **kwargs,
        )

    def test_ledger_reuses_exact_dates_sources_and_list_types(self) -> None:
        """Keep old quarter dates beyond the short dashboard window."""
        result = self.collect(
            appearances=_appearances(),
            archive_through=_NOW.date() - dt.timedelta(days=1),
            list_titles={"List"},
        )
        rows = result["homepage"]["featured"]
        assert [(r["title"], r["date"], r["kind"]) for r in rows] == [
            ("List", "2026-10-02", "fl"),
            ("Game", "2026-10-01", "fa"),
        ]
        assert result["homepage"]["good"][0]["title"] == "Good"
        assert result["homepage_sources"]["featured"]["complete"]
        assert result["homepage_sources"]["featured"]["sources"] == [
            {
                "label": "Daily source",
                "url": "https://zh.wikipedia.org/w/index.php?oldid=10",
            },
        ]

    def test_missing_sources_remain_unknown_without_requests(self) -> None:
        """Distinguish unknown observations from confirmed emptiness."""
        result = self.collect()
        assert all(value is None for value in result["homepage"].values())
        assert all(
            not row["sources"] for row in result["homepage_sources"].values()
        )

    def test_complete_archives_can_establish_empty_quality_sections(
        self,
    ) -> None:
        """Accept archive coverage without inventing an appearance."""
        result = self.collect(archive_through=dt.date(2026, 10, 3))
        assert result["homepage"]["featured"] == []
        assert result["homepage"]["good"] == []
        assert result["homepage"]["history"] is None

    def test_shared_forecasts_never_enter_actual_quarter_history(self) -> None:
        """Keep shared future estimates outside actual quarter facts."""
        row = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "kind": "fa",
        }
        result = self.collect(
            saved_homepage={
                "homepage": {
                    "featured": [
                        {**row, "date": "2026-10-02"},
                        {
                            **row,
                            "date": "2026-10-03",
                            "date_kind": "scheduled",
                        },
                        {
                            **row,
                            "date": "2026-10-05",
                            "date_kind": "scheduled",
                        },
                    ],
                },
            },
        )
        assert [r["date"] for r in result["homepage"]["featured"]] == [
            "2026-10-02",
        ]
        assert not result["homepage_sources"]["featured"]["complete"]

    def test_shared_news_retains_proven_date_semantics(self) -> None:
        """Keep proven news dates and exclude mere observations."""
        base = {"title": "Game", "url": "https://zh.wikipedia.org/wiki/Game"}
        result = self.collect(
            saved_homepage={
                "homepage": {
                    "news": [
                        {
                            **base,
                            "date": "2026-10-02",
                            "date_kind": "appearance",
                        },
                        {
                            **base,
                            "date": "2026-10-03",
                            "date_kind": "observed",
                        },
                    ],
                },
            },
        )
        assert result["homepage"]["news"] == [
            {
                **base,
                "date": "2026-10-02",
                "date_kind": "appearance",
                "source_revision": None,
            },
        ]

    @staticmethod
    def test_newsletter_includes_verified_recent_deaths_once() -> None:
        """Use the same proof with or without a matching talk notice."""
        events = pl.DataFrame(
            {
                "title": ["Game"],
                "kind": ["news"],
                "date": [dt.date(2026, 12, 16)],
                "grade": [None],
                "action": ["appeared"],
                "revision_id": [500],
            },
            schema_overrides={"grade": pl.String},
        )
        rows = [
            {
                "title": title,
                "url": "https://zh.wikipedia.org/wiki/" + title,
                "date": "2026-12-16",
                "date_kind": "appearance",
                "source_title": "Template:Itn/Recentdeaths",
                "source_revision": 100,
            }
            for title in ("Game", "Person", "Outside")
        ]
        rows.extend([
            {**rows[0], "source_revision": 101},
            {**rows[1], "date": "2026-12-15", "source_revision": None},
            {
                **rows[0],
                "date": "2026-12-15",
                "source_title": "Template:Itn",
                "source_revision": 99,
            },
        ])
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2026, 12, 17, tzinfo=dt.UTC),
            members={"Game", "Person"},
            article_history=events,
            shared_homepage={"homepage": {"news": rows}},
        )
        assert valid_newsletter(result)
        facts = result["issues"]["2027-01"]
        assert [
            (row["title"], row["date"], row["source_revision"])
            for row in facts["homepage"]["news"]
        ] == [
            ("Game", "2026-12-16", 100),
            ("Person", "2026-12-16", 100),
        ]
        issue = render_issue(Issue.parse("2027-01"), facts)
        assert (
            issue["pages"][2]["text"].count(
                "[[:Special:PermanentLink/100|12月16日]]新聞動態·最近逝世"
            )
            == 2
        )

    def test_earliest_news_revision_keeps_its_appearance(self) -> None:
        """Keep a proven display across overlapping windows."""
        appearance = {
            "title": "Game",
            "date": str(_ISSUE.start),
            "url": "https://zh.wikipedia.org/wiki/Game",
            "date_kind": "appearance",
            "source_revision": 103,
        }
        evidence = {
            "label": "Template:Itn/Recentdeaths",
            "url": "https://zh.wikipedia.org/w/index.php?oldid=103",
        }
        prior = {
            "issue": _ISSUE.value,
            "homepage": {"news": [appearance]},
            "homepage_sources": {"news": {"sources": [evidence]}},
        }
        shared = {
            "title": "Game",
            "date": str(_ISSUE.start),
            "url": "https://zh.wikipedia.org/wiki/Game?variant=zh-hant",
        }
        for kind, revision in (
            ("window_start", None),
            ("appearance", None),
            ("appearance", 105),
        ):
            with self.subTest(kind=kind, revision=revision):
                other = {
                    **shared,
                    "date_kind": kind,
                    "source_revision": revision,
                }
                facts = self.collect(
                    prior=prior,
                    saved_homepage={"homepage": {"news": [other]}},
                )
                assert facts["homepage"]["news"] == [appearance]
                assert newsletter_news(facts, []) == [appearance]

        carry = {**shared, "date_kind": "window_start"}
        facts = self.collect(saved_homepage={"homepage": {"news": [carry]}})
        notice = {**shared, "date_kind": "appearance"}
        assert newsletter_news(facts, [notice]) == [notice]
        assert newsletter_news(facts, []) == []

    def test_prior_complete_quarter_preserves_saved_facts(self) -> None:
        """Retain closed-quarter evidence after source-cache expiry."""
        row = {
            "title": "List",
            "date": "2026-10-02",
            "url": "https://zh.wikipedia.org/wiki/List",
            "kind": "fl",
        }
        prior = {
            "issue": _ISSUE.value,
            "homepage": {"featured": [row]},
            "homepage_sources": {
                "featured": {
                    "period": {"start": "2026-10-01", "end": "2026-10-04"},
                    "sources": [],
                },
            },
        }
        result = self.collect(prior=prior)
        assert result["homepage"]["featured"] == [row]
        assert result["homepage_sources"]["featured"]["complete"]
        assert prior["homepage"]["featured"] == [row]

    def test_news_visibility_precedes_revision_selection(self) -> None:
        """Withdraw ledger proofs before selecting a visible display."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        RevisionStore.local(runtime, "zhwiki").unavailable(10, queue=False)
        ledger = (
            _appearances()
            .head(1)
            .with_columns(
                field=pl.lit("itndate"),
                source_title=pl.lit("Template:Itn/Recentdeaths"),
            )
        )
        notice = {
            "title": "Game",
            "date": str(_ISSUE.start),
            "date_kind": "appearance",
            "url": "https://zh.wikipedia.org/wiki/Game",
        }
        later = {
            **notice,
            "source_title": "Template:Itn/Recentdeaths",
            "source_revision": 20,
        }
        options = {
            "appearances": ledger,
            "saved_homepage": {"homepage": {"news": [later]}},
            "withheld_news": partial(withheld_bulletins, runtime),
        }
        visible = self.collect(**options)
        assert newsletter_news(visible, []) == [
            {**notice, "source_revision": 20}
        ]
        assert visible["homepage_sources"]["news"]["sources"] == [
            {
                "label": "Template:Itn/Recentdeaths",
                "url": "https://zh.wikipedia.org/w/index.php?oldid=20",
            }
        ]
        with (
            patch.object(RevisionStore, "metadata_many", side_effect=OSError),
            self.assertLogs(
                "data.caching.dashboard_visibility", level="WARNING"
            ),
        ):
            missing = self.collect(**options)
        assert newsletter_news(missing, []) == []
        assert newsletter_news(missing, [notice]) == [notice]
        assert missing["homepage_sources"]["news"]["sources"] == []

    def test_anniversary_subjects_use_saved_ids_and_exact_revisions(
        self,
    ) -> None:
        """Use retained daily subjects without resolving pages again."""
        result = self.collect(anniversary_sources=_anniversaries())
        assert [r["date"] for r in result["homepage"]["history"]] == [
            "2026-10-03",
            "2026-10-02",
            "2026-10-01",
        ]
        assert result["homepage_sources"]["history"]["complete"]
        assert len(result["homepage_sources"]["history"]["sources"]) == 3

    def test_empty_anniversary_subjects_are_confirmed_empty(self) -> None:
        """Preserve source days with no matching project subject."""
        result = self.collect(anniversary_sources=_anniversaries(empty=True))
        assert result["homepage"]["history"] == []
        assert result["homepage_sources"]["history"]["complete"]

    def test_anniversary_gap_keeps_known_rows_with_incomplete_coverage(
        self,
    ) -> None:
        """Keep known facts while marking the coverage gap unknown."""
        result = self.collect(anniversary_sources=_anniversaries(gap=True))
        assert len(result["homepage"]["history"]) == 2
        assert not result["homepage_sources"]["history"]["complete"]

    def test_popularity_uses_display_dates_and_exact_revisions(self) -> None:
        """Check UTC display dates and canonical project membership."""
        text = (
            "* [[Alias|-{Game}-]]\n"
            "* [[Outside]]\n"
            "<!-- 2026/09/30 -->\n"
            "<noinclude>\n* [[Good]]\n</noinclude>"
        )
        reader = Mock(spec=WikiReader)
        displays = [
            {
                "timestamp": dt.datetime.fromisoformat(stamp),
                "revision": revision,
                "text": text.replace("2026/09/30", traffic),
            }
            for stamp, revision, traffic in (
                ("2026-10-01T07:45:00+08:00", 100, "2026/09/29"),
                ("2026-10-01T12:00:00+08:00", 101, "2026/09/30"),
                ("2026-10-01T13:00:00+08:00", 102, "2026/09/30"),
                ("2026-10-03T11:00:00+08:00", 103, "2026/10/02"),
                ("2026-10-04T11:00:00+08:00", 104, "2026/10/03"),
            )
        ]
        reports = [
            {
                "timestamp": dt.datetime.fromisoformat(stamp),
                "revision": revision,
                "text": "{{/header|date="
                + day
                + "}}\n| 1 || [["
                + title
                + "]] || 5000",
            }
            for stamp, revision, day, title in (
                ("2026-10-01T01:00:00+00:00", 200, "2026年9月30日", "Game"),
                ("2026-10-01T03:00:00+00:00", 201, "2026年9月30日", "Game"),
                ("2026-10-01T03:30:00+00:00", 202, "2026年10月1日", "Game"),
                ("2026-10-01T04:30:00+00:00", 203, "2026年9月30日", "Game"),
                ("2026-10-03T02:00:00+00:00", 204, "2026年10月2日", "Alias"),
                ("2026-10-03T02:30:00+00:00", 205, "2026年10月2日", "Outside"),
            )
        ]
        reader.history.side_effect = lambda title, *_: (
            displays if title == UPTRENDS_TEMPLATE else reports
        )
        reader.resolve.side_effect = lambda title: (
            "Game" if title == "Alias" else title
        )
        result = self.collect(trending_reader=reader)
        for title in (UPTRENDS_TEMPLATE, UPTRENDS_REPORT):
            reader.history.assert_any_call(title, _ISSUE.start, _NOW.date())
        trending = result["homepage"]["trending"]
        assert [
            (
                row["title"],
                row["date"],
                row["source_revision"],
                row["report_revision"],
            )
            for row in trending
        ] == [
            ("Game", "2026-10-01", 101, 201),
            ("Game", "2026-10-03", 103, 204),
        ]
        evidence = result["homepage_sources"]["trending"]
        assert evidence["complete"]
        assert evidence["sources"] == [
            {
                "label": UPTRENDS_TEMPLATE,
                "url": f"https://zh.wikipedia.org/w/index.php?oldid={revision}",
            }
            for revision in (101, 103)
        ]
        data = collect_source_facts(Reader(), now=_NOW)
        data["issues"][_ISSUE.value].update(result)
        assert valid_newsletter(data)
        trending[0]["report_revision"] = 101
        assert not valid_newsletter(data)
        trending[0]["report_revision"] = 201
        evidence["sources"][0]["label"] = "Template:Itn"
        assert not valid_newsletter(data)
        evidence["sources"][0]["label"] = UPTRENDS_TEMPLATE
        reader.history.side_effect = OSError
        with self.assertLogs(
            "tasks.zhwiki.newsletter.homepage", level="WARNING"
        ):
            partial = self.collect(
                prior=data["issues"][_ISSUE.value],
                trending_reader=reader,
                withheld_news=lambda revisions: revisions & {101, 204},
            )
        assert partial["homepage"]["trending"] == [
            {
                key: value
                for key, value in trending[1].items()
                if key != "report_revision"
            },
        ]
        assert not partial["homepage_sources"]["trending"]["complete"]
        assert (
            partial["homepage_sources"]["trending"]["sources"]
            == (evidence["sources"][1:])
        )

    @staticmethod
    def test_no_elapsed_days_remains_unavailable() -> None:
        """Keep unobserved future issues unavailable."""
        result = collect_newsletter_homepage(
            _ISSUE,
            through=_ISSUE.start,
            members=set(),
            now=_NOW,
        )
        assert all(rows is None for rows in result["homepage"].values())
        assert result["homepage_sources"] == {}

    def test_invalid_or_future_observation_bounds_are_rejected(self) -> None:
        """Reject unobserved dates and naive preparation clocks."""
        for through, now in (
            (_NOW.date() + dt.timedelta(days=1), _NOW),
            (_NOW.date(), _NOW.replace(tzinfo=None)),
        ):
            with (
                self.subTest(through=through, now=now),
                self.assertRaises(ValueError),
            ):
                collect_newsletter_homepage(
                    _ISSUE,
                    through=through,
                    members=set(),
                    now=now,
                )
