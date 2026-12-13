"""Verify English quality history from exact saved talks."""

from __future__ import annotations

import datetime as dt
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import project_data
from data.articles import history_store, quality_history
from data.articles.storage import ENGLISH_HISTORY_PATH
from shared.sources.revisions import RevisionContent
from tasks.enwiki import quality_history as collector

_CLOCK = dt.datetime(2026, 11, 20, 5, tzinfo=dt.UTC)
_CURRENT_HEAD = 201
_FORMER_HEAD = 202
_FORMER_ARTICLE = 2
_EMPTY_HEAD = 203
_HIDDEN_HEAD = 204
_REDIRECT_ARTICLE = 6
_WRONG_HEAD = 207
_REPLACEMENT_HEAD = 301
_AT_SCOPE = _CLOCK - dt.timedelta(minutes=1)
_NEW_SCOPE = _CLOCK + dt.timedelta(minutes=1)


def _members() -> pl.DataFrame:
    """Supply current, formerly recognized, and excluded project pages.

    Returns:
        One saved English membership scope.
    """
    return pl.DataFrame(
        [
            {
                "page_id": identifier,
                "page_title": f"Arcade_{identifier}",
                "talk_page_id": identifier + 100,
                "talk_page_rev": identifier + 200,
                "pa_class": grade,
                "page_namespace": 0,
                "page_is_redirect": int(identifier == _REDIRECT_ARTICLE),
            }
            for identifier, grade in enumerate(
                ("GA", "Start", "FA", "GA", "C", "GA", "FL"), start=1
            )
        ],
        schema=project_data.SCHEMA,
    ).with_columns(talk_deleted=pl.lit(0, dtype=pl.Int64))


def _body(page: int, revision: int, text: str) -> RevisionContent:
    """Construct a public revision already verified at the adapter.

    Returns:
        Revision identity, timestamp and literal talk text.
    """
    return RevisionContent(
        page, f"Talk:Arcade {page}", revision, _AT_SCOPE, "0" * 40, text
    )


def _content() -> dict[int, RevisionContent | None]:
    """Exercise English action aliases, fallback and ambiguous dates.

    Returns:
        The adapter's records for the requested heads.
    """
    return {
        _CURRENT_HEAD: _body(
            101,
            _CURRENT_HEAD,
            "{{AH|currentstatus=FFA/GA"
            "|action1=GAC|action1result=Listed|action1date=5 September 2018"
            "|action2=FAC|action2result=Passed|action2date=2020-06-06"
            "|action3=FARC|action3result=Merged|action3date=2023-01-02"
            "|action4=GAR|action4result=kept|action4date=2024-06-06"
            "|action5=GAR|action5result=listed|action5date=2025-02-04}}"
            "{{GA|date=4 February 2025}}"
            "<nowiki>{{DelistedGA|1 December 2009}}</nowiki>"
            "\n==Discussion==\n{{DelistedGA|1 December 2009}}",
        ),
        _FORMER_HEAD: _body(
            102,
            _FORMER_HEAD,
            "{{Article history|currentstatus=FFL"
            "|action1=RBP|action1result=kept|action1date=2004-05-03"
            "|action2=FLC|action2result=promoted|action2date=2011-09-02"
            "|action3=FLR|action3result=failed|action3date=2013-01-01"
            "|action4=FAC|action4result=failed|action4date=2014-02-02"
            "|action5=GAN|action5result=listed|action5date=June 2015}}"
            "{{DelistedGA|20 August 2016}}",
        ),
        _EMPTY_HEAD: _body(103, _EMPTY_HEAD, "A talk page without outcomes."),
        _HIDDEN_HEAD: None,
        _WRONG_HEAD: _body(108, _WRONG_HEAD, "{{GA|2018-01-01}}"),
    }


class TestEnglishQualityHistory(TestCase):
    """Verify outcomes, source identity and failed-refresh behavior."""

    def test_checkpoints_feed_only_the_english_projection(self) -> None:
        """Read former articles and preserve facts after a failure."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        site = OfflineSite("en", "wikipedia")
        self.enterContext(
            patch.object(collector, "dt", Mock(wraps=dt))
        ).datetime.now.return_value = _NEW_SCOPE
        self.enterContext(
            patch.object(
                collector,
                "template_aliases",
                side_effect=lambda _site, title: (
                    (title, "Template:AH")
                    if title.endswith("history")
                    else (title,)
                ),
            )
        )
        categories = pl.DataFrame({
            "page_namespace": [1, 1],
            "article_page_id": [2, 5000],
            "page_id": [102, 6000],
            "name": [
                "Delisted_good_articles",
                "Wikipedia_former_featured_lists",
            ],
        })
        reads = self.enterContext(
            patch.object(
                collector,
                "read_revision_contents",
                side_effect=[
                    _content(),
                    dict.fromkeys([
                        _REPLACEMENT_HEAD,
                        _HIDDEN_HEAD,
                        _WRONG_HEAD,
                    ]),
                ],
            )
        )
        members = _members()
        collector.refresh(
            site,
            members,
            _CLOCK,
            runtime,
            categories=categories,
            should_yield=lambda: False,
        )
        source = history_store.load(runtime / ENGLISH_HISTORY_PATH)
        assert source["page_id"].to_list() == [1, 2, 3]
        assert source["events"].list.len().to_list() == [4, 5, 0]
        assert quality_history.read_directory(runtime) is None
        history = quality_history.read_directory(runtime, wiki="enwiki")
        assert history is not None
        self.assert_events(history)
        self.assert_annual_history(history)

        changed = members.filter(
            pl.col("page_id") != _FORMER_ARTICLE
        ).with_columns(
            pl
            .when(pl.col("page_id") == 1)
            .then(pl.lit(_REPLACEMENT_HEAD))
            .otherwise(pl.col("talk_page_rev"))
            .alias("talk_page_rev")
        )
        collector.refresh(
            site,
            changed,
            _NEW_SCOPE,
            runtime,
            categories=categories,
            should_yield=lambda: False,
        )
        assert source["observed_at"].unique().to_list() == [_CLOCK]
        assert [call.args[1].to_list() for call in reads.call_args_list] == [
            [
                _CURRENT_HEAD,
                _FORMER_HEAD,
                _EMPTY_HEAD,
                _HIDDEN_HEAD,
                _WRONG_HEAD,
            ],
            [_REPLACEMENT_HEAD, _HIDDEN_HEAD, _WRONG_HEAD],
        ]
        assert (
            quality_history.read_directory(runtime, wiki="enwiki") == history
        )

    @staticmethod
    def assert_events(history: quality_history.Directory) -> None:
        """Check English promotions, delistings, and undated results."""
        values = itemgetter(
            "page_id", "revision_id", "date", "grade", "action"
        )
        assert list(map(values, history["events"])) == [
            (1, _CURRENT_HEAD, "2025-02-04", "GA", "added"),
            (1, _CURRENT_HEAD, "2023-01-02", "FA", "removed"),
            (1, _CURRENT_HEAD, "2020-06-06", "FA", "added"),
            (1, _CURRENT_HEAD, "2018-09-05", "GA", "added"),
            (2, _FORMER_HEAD, "2016-08-20", "GA", "removed"),
            (2, _FORMER_HEAD, "2013-01-01", "FL", "removed"),
            (2, _FORMER_HEAD, "2011-09-02", "FL", "added"),
            (2, _FORMER_HEAD, "2004-05-03", "FA", "added"),
            (2, _FORMER_HEAD, None, "GA", "added"),
        ]

    @staticmethod
    def assert_annual_history(history: quality_history.Directory) -> None:
        """Check increments, replacement grades, and withdrawals."""
        annual = {row["year"]: row for row in history["annual"]}
        assert annual[2020]["recognitions"] == {"FA": 1, "FL": 0, "GA": 0}
        assert annual[2023]["active"] == dict.fromkeys(
            quality_history.ENGLISH_GRADES, 0
        )
        assert annual[2023]["withdrawn"] == {"FA": 1, "FL": 0, "GA": 1}
        assert annual[2025]["active"] == {"FA": 0, "FL": 0, "GA": 1}
