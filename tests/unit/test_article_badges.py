"""Verify English scope, Wikidata batches and saved badge results."""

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
    def test_badges_from_english_titles_are_batched_per_sitelink() -> None:
        """Keep each badge attached to its original sitelink."""
        first_batch = {
            "Q1": {
                "id": "Q1",
                "sitelinks": {
                    "enwiki": _link("en.wikipedia.org", "First game"),
                    "bewiki": _link(
                        "be.wikipedia.org", "Гульня", _RECOMMENDED
                    ),
                    "be_x_oldwiki": _link(
                        "be-tarask.wikipedia.org", "Назва", _FEATURED, _GOOD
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
                f"-{number}": {
                    "missing": "",
                    "site": "enwiki",
                    "title": f"Missing {number:02d}",
                }
                for number in range(1, 50)
            },
        }
        second_batch = {
            "Q2": {
                "id": "Q2",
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
            rows = wikidata_badges.fetch_badges([
                "Series list",
                "First game",
                *(f"Missing {number:02d}" for number in range(1, 50)),
            ])
        assert {
            (qid, edition, badge) for qid, edition, _, _, _, badge in rows
        } == {
            ("Q1", "be", _RECOMMENDED),
            ("Q1", "be-tarask", _FEATURED),
            ("Q1", "be-tarask", _GOOD),
            ("Q2", "en", _GOOD_LIST),
        }
        assert [
            len(call.args[0]["titles"]) for call in load.call_args_list
        ] == [
            50,
            1,
        ]
        assert load.call_args.args[1] == "sitelinks/urls"

    def test_failed_refresh_retains_previous_complete_result(self) -> None:
        """Collect English scope and retain the last complete result."""
        members = pl.DataFrame({
            "page_title": [
                "List_of_games",
                "Unassessed_game",
                "Redirect",
                "WikiProject",
                "Disambiguation",
            ],
            "page_namespace": [0, 0, 0, 4, 0],
            "page_is_redirect": [0, 0, 1, 0, 0],
            "pa_class": ["List", None, "GA", "Project", "Disambig"],
        })
        entities = {
            "Q3": {
                "id": "Q3",
                "sitelinks": {
                    "enwiki": _link("en.wikipedia.org", "List of games"),
                    "dewiki": _link("de.wikipedia.org", "Liste", _GOOD_LIST),
                },
            },
            "-1": {
                "missing": "",
                "site": "enwiki",
                "title": "Unassessed game",
            },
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
            patch.object(wikidata_badges.pywikibot, "Site") as site,
        ):
            runtime = Path.cwd()
            load = site.return_value.loadcontent
            load.return_value = entities
            article_badges.fetch(_OBSERVED)
            scope.assert_called_once_with(
                "enwiki", "Video games", _OBSERVED.date(), runtime=runtime
            )
            assert load.call_args.args[0]["titles"] == (
                "List of games",
                "Unassessed game",
            )
            saved = badges.read(runtime)
            assert saved is not None
            assert saved.badges["badge"].to_list() == [_GOOD_LIST]

            load.return_value = {}
            with self.assertRaisesRegex(ValueError, "Invalid Wikidata"):
                article_badges.fetch(_OBSERVED + dt.timedelta(days=1))
            previous = badges.read(runtime)
            assert previous is not None
            assert previous.observed_at == _OBSERVED

            load.return_value = {
                f"-{index}": {"missing": "", "site": "enwiki", "title": title}
                for index, title in enumerate(
                    load.call_args.args[0]["titles"], 1
                )
            }
            article_badges.fetch(_OBSERVED + dt.timedelta(days=2))
            empty = badges.read(runtime)
            assert empty is not None
            assert empty.badges.is_empty()
