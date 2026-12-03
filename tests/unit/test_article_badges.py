"""Verify Wikidata scope, sitelink batches and saved badge results."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from contextlib import chdir, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import badges
from runtime.fetch import article_badges
from shared.sources import wikidata_badges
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
            "page_title": ["Member"],
            "pa_class": [None],
        })
        observed = pl.DataFrame({
            "zh_title": ["No banner", "Redirect"],
            "zh_is_redirect": [0, 1],
        })
        with (
            patch.object(
                wikidata_badges, "fetch_item_ids", return_value=set()
            ),
            patch.object(
                wikidata_badges, "fetch_sitelinks", return_value=rows
            ),
            patch.object(
                wikidata_badges, "fetch_language_usage", return_value=[]
            ),
            patch.object(
                badge_source, "fetch_zh_page_states", return_value=observed
            ) as read,
        ):
            links, _ = badge_source.collect(members)
        assert set(read.call_args.args[0]) == set(titles[1:])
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
            rows = wikidata_badges.fetch_sitelinks(
                f"Q{number}" for number in range(100, 151)
            )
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
        assert load.call_args.args[1] == "sitelinks/urls"

    def test_failed_refresh_retains_previous_complete_result(self) -> None:
        """Keep foreign-only topics through source failures."""
        members = pl.DataFrame({
            "page_title": ["遊戲_列表", "Redirect", "WikiProject"],
            "page_namespace": [0, 0, 4],
            "page_is_redirect": [0, 1, 0],
            "pa_class": ["乙", "优良", "专题"],
        })
        entities = {
            "Q3": {
                "id": "Q3",
                "sitelinks": {
                    "zhwiki": _link("zh.wikipedia.org", "遊戲 列表"),
                    "dewiki": _link("de.wikipedia.org", "Liste", _GOOD_LIST),
                },
            },
            "Q4": {"id": "Q4", "missing": ""},
        }
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.side_effect = [
            _OBSERVED,
            _OBSERVED + dt.timedelta(days=2),
        ]
        with (
            TemporaryDirectory() as temporary,
            chdir(temporary),
            patch.object(article_badges, "dt", clock),
            patch.object(
                article_badges, "collection_run", return_value=nullcontext()
            ),
            patch.object(
                article_badges.project_data,
                "read_snapshot",
                return_value=SimpleNamespace(tables={"members": members}),
            ) as scope,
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
                    {"item": "http://www.wikidata.org/entity/Q3"},
                    {"item": "http://www.wikidata.org/entity/Q4"},
                ]
            )
            article_badges.fetch(_OBSERVED)
            scope.assert_called_once_with(
                "zhwiki", "电子游戏", _OBSERVED.date(), runtime=runtime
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

            load.return_value = {}
            with self.assertRaisesRegex(ValueError, "Invalid Wikidata"):
                article_badges.fetch(_OBSERVED + dt.timedelta(days=1))
            previous = badges.read(runtime)
            assert previous is not None
            assert previous.observed_at == _OBSERVED

            load.return_value = {
                qid: {"id": qid, "missing": ""}
                for qid in load.call_args.args[0]["ids"]
            }
            article_badges.fetch(_OBSERVED + dt.timedelta(days=2))
            empty = badges.read(runtime)
            assert empty is not None
            assert empty.sitelinks.is_empty()
