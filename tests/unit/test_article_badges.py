"""Verify Wikidata scope, sitelink batches and saved badge results."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

import polars as pl

from data.articles import badge_progress, badges
from data.reports import ReportResult, ReportStore, report_key
from runtime.fetch import article_badges
from shared.project_base import PAGES_SCHEMA
from shared.sources import wikidata_badges
from shared.support.retries import RetryLaterError
from shared.wiki_badges import VIDEO_GAME_SUBJECT_CLASSES
from tasks.articles import badges as badge_source

_OBSERVED = dt.datetime(2026, 12, 2, 0, 15, tzinfo=dt.UTC)
_FEATURED = "Q17437796"
_GOOD = "Q17437798"
_RECOMMENDED = "Q17559452"
_GOOD_LIST = "Q51759403"


def _link(host: str, title: str, *badges: str) -> dict:
    """Build the Wikidata API fields for a synthetic sitelink.

    Returns:
        The source title, URL, and badges.
    """
    return {
        "title": title,
        "url": f"https://{host}/wiki/{title.replace(' ', '_')}",
        "badges": list(badges),
    }


class ArticleBadgeTests(TestCase):
    """Cover the read-only collector and its complete observations."""

    @staticmethod
    def test_incompatible_generation_remains_intact() -> None:
        """Leave an earlier format in place until a current capture."""
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = ReportStore(root / "data/parsed")
            key = report_key("article-badges", "wikidatawiki", "Video games")
            for day, metadata in enumerate(({}, {"schema": 1})):
                store.write(
                    key,
                    ReportResult(
                        family="article-badges",
                        tables={
                            "sitelinks": pl.DataFrame(
                                schema=badges.SITELINK_SCHEMA
                            ),
                            "languages": pl.DataFrame(
                                schema=badges.LANGUAGE_SCHEMA
                            ),
                        },
                        metadata=metadata,
                    ),
                    "",
                    run_id=uuid4().hex,
                    started_at=_OBSERVED + dt.timedelta(days=day),
                    target={"site": "wikidatawiki", "title": "Video games"},
                )
                before = badges.identity(root)
                assert badges.read(root) is None
                assert badges.identity(root) == before
                assert store.read(key) is not None

    @staticmethod
    def test_chinese_status_uses_nonredirect_articles() -> None:
        """Keep topics with absent or redirected Chinese pages."""
        titles = ["Member", "No banner", "Redirect", "Missing"]
        rows = [
            (
                f"Q{i}",
                code,
                title,
                f"https://{code}.wikipedia.org/wiki/{i}",
                [],
            )
            for i, title in enumerate(titles, 1)
            for code in ("en", "zh")
        ]
        members = pl.DataFrame({
            "page_namespace": [0],
            "page_is_redirect": [0],
            "page_deleted": [0],
            "page_title": ["Member"],
            "pa_class": [None],
        })
        pages = pl.DataFrame({
            "page_namespace": [0, 0],
            "page_title": ["No_banner", "Redirect"],
            "page_is_redirect": [0, 1],
            "deleted": [0, 0],
        })
        raw = badge_source.Coverage(
            _OBSERVED.date(),
            pl.DataFrame(schema=badges.ITEM_SCHEMA),
            pl.DataFrame(rows, schema=badges.RAW_SCHEMA, orient="row"),
            pl.DataFrame(schema=badges.LANGUAGE_SCHEMA),
        )
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = badge_source.Project(
                _OBSERVED,
                members,
                pages,
                pl.DataFrame(schema={"page_title": pl.String}),
            )
            assert badge_source.project_observation(root, raw, project) is None
            assert badges.external_titles(root)[0] == "Missing"
            requested = pl.DataFrame({"page_title": ["Missing"]})
            project = badge_source.Project(
                _OBSERVED, members, pages, requested
            )
            result = badge_source.project_observation(root, raw, project)
            assert result is not None
            links = result.sitelinks
        assert links.filter(pl.col("edition") == "en").height == len(titles)
        assert dict(
            links
            .filter(pl.col("edition") == "zh")
            .select("title", "pa_class")
            .iter_rows()
        ) == {
            "Member": "未评",
            "No banner": None,
        }

    @staticmethod
    def test_wikidata_items_are_batched_by_qid() -> None:
        """Keep unbadged links and skip other projects and redirects."""
        first_batch = {
            "Q100": {
                "id": "Q100",
                "lastrevid": 1000,
                "sitelinks": {
                    "jawiki": _link("ja.wikipedia.org", "ゲーム"),
                    "bewiki": _link(
                        "be.wikipedia.org", "Гульня", _RECOMMENDED
                    ),
                    "be_x_oldwiki": _link(
                        "be-tarask.wikipedia.org",
                        "Назва",
                        _FEATURED,
                        _GOOD,
                        _GOOD,
                    ),
                    "frwiki": _link(
                        "fr.wikipedia.org", "Renvoi", _GOOD, "Q70894304"
                    ),
                    "enwikisource": _link(
                        "en.wikisource.org", "Game manual", _FEATURED
                    ),
                },
            },
            **{
                f"Q{number}": {
                    "id": f"Q{number}",
                    "missing": "",
                }
                for number in range(101, 150)
            },
        }
        second_batch = {
            "Q150": {
                "id": "Q150",
                "lastrevid": 1500,
                "sitelinks": {
                    "enwiki": _link(
                        "en.wikipedia.org", "Series list", _GOOD_LIST
                    ),
                },
            },
        }
        with patch.object(wikidata_badges.pywikibot, "Site") as site:
            load = site.return_value.loadcontent
            load.side_effect = [first_batch, second_batch]
            batches = list(
                wikidata_badges.entity_batches(
                    f"Q{number}" for number in range(100, 151)
                )
            )
            rows = [link for _, links in batches for link in links]
            assert batches[1][0] == [("Q150", 1500)]
        assert {
            (qid, edition): badges for qid, edition, _, _, badges in rows
        } == {
            ("Q100", "ja"): [],
            ("Q100", "be"): [_RECOMMENDED],
            ("Q100", "be-tarask"): [_FEATURED, _GOOD],
            ("Q150", "en"): [_GOOD_LIST],
        }
        assert [len(call.args[0]["ids"]) for call in load.call_args_list] == [
            50,
            1,
        ]
        assert load.call_args.args[1:] == ("info", "sitelinks/urls")

    def test_failed_refresh_retains_previous_complete_result(self) -> None:
        """Keep foreign-only topics through source failures."""
        members = pl.DataFrame({
            "page_title": ["遊戲_列表", "Redirect", "WikiProject"],
            "page_namespace": [0, 0, 4],
            "page_is_redirect": [0, 1, 0],
            "pa_class": ["乙", "优良", "专题"],
            "page_deleted": [0, 0, 0],
        })
        entities = {
            "Q3": {
                "id": "Q3",
                "lastrevid": 3,
                "sitelinks": {
                    "zhwiki": _link("zh.wikipedia.org", "遊戲 列表"),
                    "dewiki": _link("de.wikipedia.org", "Liste", _GOOD_LIST),
                },
            },
            "Q4": {"id": "Q4", "missing": ""},
        }
        with (
            TemporaryDirectory() as temporary,
            chdir(temporary),
            patch.object(
                article_badges, "collection_run", return_value=nullcontext()
            ),
            patch.object(
                article_badges.project_base,
                "project_members",
                side_effect=lambda *_, cycle, **__: (
                    cycle + dt.timedelta(microseconds=9),
                    members,
                ),
            ) as scope,
            patch.object(
                article_badges.project_base,
                "table",
                side_effect=lambda _wiki, name, **_: pl.DataFrame(
                    schema=PAGES_SCHEMA
                    if name == "pages"
                    else {"page_title": pl.String}
                ),
            ),
            patch.object(wikidata_badges, "SparqlQuery") as sparql,
            patch.object(wikidata_badges.pywikibot, "Site") as site,
        ):
            runtime = Path.cwd()
            load = site.return_value.loadcontent
            load.return_value = entities
            select = sparql.return_value.select
            select.side_effect = lambda query: (
                [{"edition": "de", "speakers": "100000000"}]
                if "wdt:P1098" in query
                else [
                    {
                        "item": "http://www.wikidata.org/entity/Q3",
                        "version": "3",
                    },
                    {
                        "item": "http://www.wikidata.org/entity/Q4",
                        "version": "4",
                    },
                ]
            )
            article_badges.fetch(_OBSERVED)
            scope.assert_called_once_with(
                "zhwiki", "电子游戏", cycle=_OBSERVED, runtime=runtime
            )
            assert any(
                "wd:Q7889" in call.args[0] for call in select.call_args_list
            )
            assert any(
                "wd:Q27666158" in call.args[0]
                for call in select.call_args_list
            )
            sparql.assert_called_with(
                endpoint="https://query.wikidata.org/sparql",
                entity_url="http://www.wikidata.org/entity/",
                max_retries=0,
            )
            assert load.call_args.args[0]["ids"] == ("Q3", "Q4")

            saved = badges.read(runtime)
            assert saved is not None
            assert saved.sitelinks.select(
                "edition", "pa_class", "badges"
            ).sort("edition").rows() == [
                ("de", None, [_GOOD_LIST]),
                ("zh", "乙", []),
            ]
            assert saved.languages.rows() == [("de", 100_000_000)]

            assert saved.observed_at == _OBSERVED + dt.timedelta(
                microseconds=9
            )
            later = _OBSERVED + dt.timedelta(minutes=15)
            members = members.with_columns(pl.lit("甲").alias("pa_class"))
            select.reset_mock()
            load.reset_mock()
            article_badges.fetch(later)
            select.assert_not_called()
            load.assert_not_called()
            changed = badges.read(runtime)
            assert changed is not None
            assert changed.sitelinks["pa_class"].drop_nulls().to_list() == [
                "甲"
            ]
            load.return_value = {}
            with self.assertRaisesRegex(ValueError, "Invalid Wikidata"):
                article_badges.fetch(_OBSERVED + dt.timedelta(days=1))
            previous = badges.read(runtime)
            assert previous is not None
            assert previous.observed_at == later + dt.timedelta(microseconds=9)
            assert load.call_args.args[0]["ids"] == ("Q4",)
            select.reset_mock()

            load.return_value = {
                qid: {"id": qid, "missing": ""}
                for qid in load.call_args.args[0]["ids"]
            }
            article_badges.fetch(_OBSERVED + dt.timedelta(days=1))
            select.assert_not_called()
            assert load.call_args.args[0]["ids"] == ("Q4",)
            select.side_effect = None
            select.return_value = []
            article_badges.fetch(_OBSERVED + dt.timedelta(days=2))
            empty = badges.read(runtime)
            assert empty is not None
            assert empty.sitelinks.is_empty()

    @staticmethod
    def test_deadline_checkpoint_skips_completed_queries_and_entities() -> (
        None
    ):
        """Resume a daily scope without repeating checked items."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                wikidata_badges,
                "fetch_revisions",
                return_value={"Q1": 1, "Q2": 2},
            ) as queries,
            patch.object(
                wikidata_badges, "fetch_language_usage", return_value=[]
            ) as languages,
            patch.object(wikidata_badges, "entity_batches") as batches,
            patch.object(badge_source, "monotonic", return_value=0) as clock,
        ):
            root = Path(temporary)
            day = _OBSERVED.date()
            first = [("Q1", 1)]
            second = [("Q2", 2)]

            def pause_after_first(_items: object) -> list:
                clock.return_value = 10
                return [(first, []), (second, [])]

            batches.side_effect = pause_after_first
            assert badge_source.collect(root, day, None, 10) is None
            assert badges.read(root) is None
            queries.reset_mock()
            languages.reset_mock()
            batches.reset_mock()
            clock.return_value = 0
            batches.side_effect = None
            batches.return_value = [(second, [])]
            coverage = badge_source.collect(root, day, None, 10)
            assert coverage is not None
            assert coverage.items.rows() == [*first, *second]
            assert batches.call_args.args[0].to_list() == ["Q2"]
            queries.assert_not_called()
            languages.assert_not_called()

    def test_throttled_query_preserves_class_prefix_and_delay(self) -> None:
        """Keep complete classes and observe a server retry deadline."""
        day = _OBSERVED.date()
        with (
            TemporaryDirectory() as temporary,
            patch.object(wikidata_badges, "SparqlQuery") as sparql,
            patch.object(badge_source, "time", return_value=time()) as clock,
        ):
            runtime = Path(temporary)
            client = sparql.return_value
            response = client.get_last_response.return_value
            response.status_code = 429
            response.headers = {"Retry-After": "1800"}
            client.select.side_effect = [[], None]
            with self.assertLogs(level="WARNING"):
                assert (
                    badge_source.collect(runtime, day, None, monotonic() + 10)
                    is None
                )
            saved = badge_progress.resume(runtime, day)
            assert saved.classes == 1
            assert saved.retry_at >= clock.return_value + 1800
            client.select.reset_mock()
            for boundary in (day, day + dt.timedelta(days=1)):
                assert (
                    badge_source.collect(
                        runtime, boundary, None, monotonic() + 10
                    )
                    is None
                )
            client.select.assert_not_called()
            clock.return_value = saved.retry_at
            client.select.side_effect = None
            client.select.return_value = []
            found = badge_source.collect(runtime, day, None, monotonic() + 10)
            assert found is not None
            queries = [call.args[0] for call in client.select.call_args_list]
            assert f"wd:{VIDEO_GAME_SUBJECT_CLASSES[1]} " in queries[0]
            assert len(queries) == len(VIDEO_GAME_SUBJECT_CLASSES)
            client.select.reset_mock()
            tomorrow = day + dt.timedelta(days=1)
            restarted = badge_source.collect(
                runtime, tomorrow, None, monotonic() + 10
            )
            assert restarted is not None
            assert restarted.day == tomorrow
            first = client.select.call_args_list[0].args[0]
            assert f"wd:{VIDEO_GAME_SUBJECT_CLASSES[0]} " in first
            assert (
                client.select.call_count == len(VIDEO_GAME_SUBJECT_CLASSES) + 1
            )

    @skipUnless(os.name == "posix", "The scheduled worker uses POSIX timers.")
    def test_interrupted_entity_read_saves_only_complete_batches(self) -> None:
        """Disarm the watchdog before persisting a complete prefix."""
        previous = signal.getsignal(signal.SIGALRM)
        items = {f"Q{number}": number for number in range(100, 151)}
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                wikidata_badges, "fetch_revisions", return_value=items
            ),
            patch.object(
                wikidata_badges, "fetch_language_usage", return_value=[]
            ),
            patch.object(wikidata_badges.pywikibot, "Site") as site,
        ):

            def response(params: dict, *_props: object) -> dict:
                if params["ids"] == ("Q150",):
                    signal.raise_signal(signal.SIGALRM)
                return {
                    item: {"id": item, "missing": ""} for item in params["ids"]
                }

            site.return_value.loadcontent.side_effect = response
            site.return_value.throttle.retry_after = 1800
            now = time()
            root = Path(temporary)
            with self.assertLogs(level="WARNING"):
                assert (
                    badge_source.collect(
                        root, _OBSERVED.date(), None, monotonic() + 10
                    )
                    is None
                )
            assert signal.getsignal(signal.SIGALRM) == previous
            assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)
            saved = badge_progress.resume(root, _OBSERVED.date())
            assert saved.items.height == len(items) - 1
            assert saved.retry_at >= now + 1800
            assert badges.read(root) is None

    @skipUnless(os.name == "posix", "The scheduled worker uses POSIX timers.")
    def test_read_window_disarms_after_timeout_and_client_error(self) -> None:
        """Release the worker timer on all exit paths."""
        previous = signal.getsignal(signal.SIGALRM)
        with (
            self.assertRaises(RetryLaterError),
            wikidata_badges.read_window(1),
        ):
            signal.raise_signal(signal.SIGALRM)
        assert signal.getsignal(signal.SIGALRM) == previous
        assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)
        with self.assertRaises(ValueError), wikidata_badges.read_window(1):
            badges.validate_languages(pl.DataFrame())
        assert signal.getsignal(signal.SIGALRM) == previous
        assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)

    @staticmethod
    def test_background_reader_leaves_process_timers_alone() -> None:
        """Allow offline threaded callers without process signals."""

        def work() -> None:
            with wikidata_badges.read_window(60):
                pass

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(work).result()
