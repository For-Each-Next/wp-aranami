"""Verify shared project links, cohort pinning and daily comparisons."""

# The suite uses unittest for exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from sqlalchemy.dialects import mysql
from sqlalchemy.sql.selectable import Select

from data import project_base
from data.articles import badges, project_links as store
from data.paths import artifact_path
from shared.project_base import (
    CATEGORY_SCHEMA,
    MEMBER_SCHEMA,
    PAGES_SCHEMA,
    ProjectBase,
)
from shared.sources.quarry import enwp
from tasks.articles import project_links as task

_CYCLE = dt.datetime(2026, 12, 5, tzinfo=dt.UTC)
_NEXT = _CYCLE + dt.timedelta(minutes=15)
_EN_DELAY = dt.timedelta(seconds=14)
_ZH_DELAY = dt.timedelta(seconds=7)
_WIKIDATA = _CYCLE + dt.timedelta(seconds=20)
_LABELS = _CYCLE + dt.timedelta(seconds=27)


def _links() -> pl.DataFrame:
    """Return bilingual links from a complete simulated query."""
    return pl.DataFrame({
        "item_id": [1, 1, 2, 3, 4],
        "wiki": ["zhwiki", "enwiki", "enwiki", "zhwiki", "zhwiki"],
        "title": [
            "配对",
            "Video game",
            "Companion",
            "External title",
            "Redirect",
        ],
    })


def _projects(runtime: Path, cycle: dt.datetime, *, grade: str = "GA") -> None:
    """Commit two source clocks with colliding wiki-scoped IDs."""
    for wiki, project, delay, articles in (
        ("zhwiki", "电子游戏", _ZH_DELAY, (("配对", "Q1", "乙"),)),
        (
            "enwiki",
            "Video games",
            _EN_DELAY,
            (
                ("Video_game", "Q1", grade),
                ("Companion", "Q2", "GA"),
                ("Other", "Q3", "GA"),
                ("Redirected", "Q4", "GA"),
                ("No_item", None, "Start"),
            ),
        ),
    ):
        members = pl.DataFrame(
            [
                {
                    "membership_project": project,
                    "page_id": number,
                    "page_namespace": 0,
                    "page_title": title,
                    "page_is_redirect": 0,
                    "page_revision": number + 100,
                    "qid": qid,
                    "pa_class": assessment,
                }
                for number, (title, qid, assessment) in enumerate(articles, 1)
            ],
            schema=MEMBER_SCHEMA,
        )
        pages = pl.DataFrame(
            [
                {
                    "page_id": 42,
                    "page_title": "Redirect",
                    "page_is_redirect": 1,
                    "page_namespace": 0,
                }
            ],
            schema=PAGES_SCHEMA,
        )
        base = ProjectBase(
            cycle + delay, members, pl.DataFrame(schema=CATEGORY_SCHEMA), pages
        )
        project_base.capture(
            wiki, cycle, lambda base=base: base, runtime=runtime
        )


class TestLinkQueries(TestCase):
    """Exercise the read-only Replica statement contracts."""

    @staticmethod
    def test_label_priority_uses_termstore_and_label_type_join() -> None:
        """Prefer zh-tw labels and exclude other term types."""
        replica = Mock()
        replica.query.return_value.collect_timed.return_value = (
            _LABELS,
            pl.DataFrame({
                "item_id": [1, 1, 1, 2],
                "lang": ["zh", "zh-cn", "zh-tw", "yue"],
                "label": ["general", "simplified", "traditional", "Cantonese"],
            }),
        )
        with patch.object(
            enwp.Replica,
            "wikidata_terms",
            return_value=replica,
        ) as terms:
            stamp, labels = enwp.fetch_wikidata_labels([2, 1, 1])
        terms.assert_called_once_with()
        assert stamp == _LABELS
        assert labels.to_dict(as_series=False) == {
            "item_id": [1, 2],
            "label": ["traditional", "Cantonese"],
        }
        statement = replica.query.call_args.args[0]
        compiled = statement.compile(dialect=mysql.dialect())
        assert "JOIN wbt_type" in str(compiled)
        assert "label" in compiled.params.values()

    def test_one_indexed_statement_for_both_edition_links(self) -> None:
        """Bind item IDs and both wiki names without repeated reads."""
        replica = Mock()
        link_rows = _links()
        replica.query.return_value.collect_timed.return_value = (
            _WIKIDATA,
            link_rows,
        )
        with patch.object(enwp, "Replica", return_value=replica) as db:
            stamp, rows = enwp.fetch_project_links([*range(1, 502), 2])
            db.assert_called_once_with("wikidatawiki")
            replica.query.assert_called_once()
            statement = replica.query.call_args.args[0]
            assert isinstance(statement, Select)
            compiled = statement.compile(dialect=mysql.dialect())
            assert list(range(1, 502)) in compiled.params.values()
            assert ["zhwiki", "enwiki"] in compiled.params.values()
            assert "LIMIT" in str(compiled)
            assert stamp == _WIKIDATA
            assert rows.equals(link_rows)
            duplicate = pl.concat([link_rows, link_rows.head(1)])
            replica.query.return_value.collect_timed.return_value = (
                _WIKIDATA,
                duplicate,
            )
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                enwp.fetch_project_links([1, 2, 3, 4])


class TestProjectLinks(TestCase):
    """Keep both directions and the daily comparison traceable."""

    def setUp(self) -> None:
        """Capture complete fixture membership without a network."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        _projects(self.runtime, _CYCLE)
        self.source = self.enterContext(
            patch.object(
                task, "fetch_project_links", return_value=(_WIKIDATA, _links())
            )
        )
        self.labels = self.enterContext(
            patch.object(
                task,
                "fetch_wikidata_labels",
                return_value=(
                    _LABELS,
                    pl.DataFrame({"item_id": [2], "label": ["同伴"]}),
                ),
            )
        )

    def test_both_directions_and_independent_daily_clock(self) -> None:
        """Keep the daily comparison when a live assessment changes."""
        task.refresh(_CYCLE, runtime=self.runtime)
        task.refresh(_CYCLE, runtime=self.runtime)
        self.source.assert_called_once_with([1, 2, 3, 4])
        self.labels.assert_called_once_with([2])
        articles = store.counterparts(
            self.runtime, "enwiki", observed_at=_CYCLE + _EN_DELAY
        )
        assert articles.sort("page_id").rows() == [
            (1, "配对", "乙"),
            (2, None, None),
            (3, "External title", None),
            (4, None, None),
            (5, None, None),
        ]
        query_links = store.counterparts(
            self.runtime, "enwiki", include_redirects=True
        )
        assert query_links["zh_title"].to_list() == [
            "配对",
            None,
            "External title",
            "Redirect",
            None,
        ]
        assert store.counterparts(self.runtime, "zhwiki").rows() == [
            (1, "Video_game", "GA")
        ]
        daily = store.comparison(self.runtime, observed_at=_CYCLE + _EN_DELAY)
        assert daily[1].rows() == [(2, "同伴")]
        assert (
            daily[2]
            .filter(pl.col("zh_title") == "Redirect")["zh_is_redirect"]
            .item()
            == 1
        )
        assert store.external_titles(self.runtime) == (
            "External_title",
            "Redirect",
        )
        _projects(self.runtime, _NEXT, grade="FA")
        self.source.return_value = (_NEXT + dt.timedelta(seconds=19), _links())
        task.refresh(_NEXT, runtime=self.runtime)
        assert store.counterparts(
            self.runtime, "zhwiki", observed_at=_NEXT + _ZH_DELAY
        ).rows() == [(1, "Video_game", "FA")]
        assert store.counterparts(
            self.runtime, "zhwiki", observed_at=_CYCLE + _ZH_DELAY
        ).rows() == [(1, "Video_game", "GA")]
        with self.assertRaises(FileNotFoundError):
            store.comparison(self.runtime, observed_at=_NEXT + _EN_DELAY)
        self.labels.assert_called_once_with([2])

    def test_daily_titles_precede_badges_and_live_additions(self) -> None:
        """Share one bounded extra-title list with the next capture."""
        task.refresh(_CYCLE, runtime=self.runtime)
        _projects(self.runtime, _NEXT)
        self.source.return_value = (
            _NEXT + dt.timedelta(seconds=19),
            _links().with_columns(
                pl.col("title").replace({"External title": "Live only"})
            ),
        )
        task.refresh(_NEXT, runtime=self.runtime)
        badges.request_titles(
            self.runtime,
            pl.DataFrame({
                "page_title": ["Redirect", "Badge"],
                "checked_at": [_CYCLE, None],
                "available": [False, None],
            }),
        )
        assert store.external_titles(self.runtime) == (
            "External_title",
            "Redirect",
            "Badge",
            "Live_only",
        )
        with patch.object(store, "MAX_EXTRA_TITLES", 3):
            assert store.external_titles(self.runtime) == (
                "External_title",
                "Redirect",
                "Badge",
            )

    def test_label_retry_skips_complete_link_capture(self) -> None:
        """Retry a termstore error with the saved sitelinks."""
        self.labels.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            task.refresh(_CYCLE, runtime=self.runtime)
        assert store.latest_comparison(self.runtime) is None
        self.labels.side_effect = None
        task.refresh(_CYCLE, runtime=self.runtime)
        assert store.latest_comparison(self.runtime) is not None
        self.source.assert_called_once()

    def test_corrupt_daily_rebuild_reuses_quarter_links(self) -> None:
        """Repair daily bytes using the committed quarter links."""
        task.refresh(_CYCLE, runtime=self.runtime)
        current = store.latest_comparison(self.runtime)
        assert current is not None
        artifact_path(current.path, "labels.parquet").write_bytes(b"invalid")
        with self.assertLogs("data", level="WARNING"):
            task.refresh(_CYCLE, runtime=self.runtime)
        self.source.assert_called_once()
        daily = store.comparison(self.runtime, observed_at=_CYCLE + _EN_DELAY)
        assert daily[1].rows() == [(2, "同伴")]

    def test_failed_new_link_capture_keeps_previous(self) -> None:
        """Avoid exposing stale grades as part of a new cohort."""
        task.refresh(_CYCLE, runtime=self.runtime)
        _projects(self.runtime, _NEXT, grade="FA")
        self.source.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            task.refresh(_NEXT, runtime=self.runtime)
        assert store.counterparts(self.runtime, "zhwiki").rows() == [
            (1, "Video_game", "GA")
        ]
        with self.assertRaises(FileNotFoundError):
            store.counterparts(
                self.runtime, "zhwiki", observed_at=_NEXT + _ZH_DELAY
            )
