"""Verify that HTTP drafts use only their saved annual series."""

# Exact chart fixtures make preservation and cache invalidation visible.

from __future__ import annotations

import datetime as dt
import json
from html import unescape
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import mwparserfromhell
from starlette.testclient import TestClient

from data.newsletter.archive import DEFAULT_PATH, NewsletterDraftArchive
from data.newsletter.historical import import_historical_data
from data.newsletter.observations import OBSERVATIONS_PATH, save_observation
from data.newsletter.schema import valid_newsletter
from data.paths import artifact_path
from shared.newsletter import SUFFIXES, Issue
from webservice.server import create_app

_DAY = dt.date(2026, 10, 31)
_CLOCK = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
_ISSUE = Issue.parse("2027-01")
_COUNTS = dict.fromkeys(("total", "fa", "fl", "ga", "dyk", "bplus", "topics"))
_URL = "/newsletter/?issue=2027-01&date=2026-10-31&lang=en"
_UNKNOWN = "尚未取得歷年新條目推薦入選次數與條目建立年份的完整資料。"
_TREND = "{{#invoke:PJ:VG/NL/graph|annual_trends|"
_OLD_CHARTS = Path("data/webservice/newsletter-charts")


def _trend_data(text: str) -> dict[str, list[int | bool]]:
    """Read the two annual series from the editable draft.

    Returns:
        Years, appearances and articles from one trend invocation.
    """
    assert _UNKNOWN not in text
    assert "/newsletter/charts/" not in text
    assert text.count(_TREND) == 1
    trend = mwparserfromhell.parse(text[text.index(_TREND) :]).nodes[0]
    assert isinstance(trend, mwparserfromhell.nodes.Template)
    assert trend.get("2").value.strip() == "600px"
    assert trend.get("3").value.strip() == "center"
    (badge,) = trend.get("title").value.filter_templates()
    assert badge.name.matches("Badge")
    return json.loads(str(trend.get("data").value))


def _review() -> dict:
    """Return a valid pre-series annual observation.

    Returns:
        Saved current-year counts with unknown historical totals.
    """
    return {
        "year": 2026,
        "period": "2026-01-01/2027-01-01",
        "observation_end": "2026-11-01",
        "complete": False,
        "overview": _COUNTS,
        "previous_overview": _COUNTS,
        "quality_changes": [],
        "dyk": [],
        "awards": [],
        "newcomers": [],
        "dyk_current": {"date": "2026-11-01", "count": 2},
    }


def _annual_review(clock: dt.datetime, dyk: int, articles: int) -> dict:
    """Prepare independent annual counts and an earlier catalog time.

    Returns:
        An annual review containing both chart observations.
    """
    review = _review()
    del review["dyk_current"]
    review["observation_end"] = clock.date().isoformat()
    review["dyk_years"] = [
        {"year": 2025, "count": 36},
        {"year": 2026, "count": dyk},
    ]
    review["creation_years"] = [
        {"year": 2025, "count": 290},
        {"year": 2026, "count": articles},
    ]
    review["creation_observed_at"] = (
        clock - dt.timedelta(hours=25)
    ).isoformat()
    return review


def _seed() -> dict:
    """Build an explicit synthetic historical import fixture.

    Returns:
        One covered baseline with no invented page or revision evidence.
    """
    return {
        "schema": 1,
        "dataset": "newsletter-audited-historical-aggregates",
        "rows": [
            {
                "kind": "dyk_cumulative",
                "date": "2025-12-31",
                "grade": None,
                "count": 41,
                "source_title": None,
                "source_revision": None,
                "source_url": None,
                "license": None,
                "coverage": "cumulative-through-date",
                "audited_on": "2026-11-02",
                "source_note": "Offline fixture.",
            },
        ],
    }


def _files(runtime: Path) -> dict[Path, bytes]:
    """Read exact saved contents for write detection.

    Returns:
        Every retained file and its original bytes.
    """
    return {
        path: path.read_bytes()
        for path in runtime.rglob("*")
        if path.is_file()
    }


class HistoricalNewsletterRequests(TestCase):
    """Use only validated retained figures during HTTP rendering."""

    def setUp(self) -> None:
        """Create an isolated saved archive and real HTTP client."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.archive = NewsletterDraftArchive(self.runtime / DEFAULT_PATH)
        self.client = self.enterContext(TestClient(create_app(self.runtime)))

    def _save_feature(self, review: dict | None = None) -> None:
        """Retain an independent annual archive before the request."""
        self.archive.save_feature(
            _ISSUE,
            _review() if review is None else review,
            generated_at=_CLOCK,
        )

    def _get(self, url: str = _URL) -> tuple[int, str]:
        """Exercise HTTP while forbidding source clients and writes.

        Returns:
            HTTP status and decoded source wikitext within the HTML.
        """
        before = _files(self.runtime)
        with (
            patch("pywikibot.Site", side_effect=AssertionError("source")),
            patch(
                "pywikibot.Page.__init__",
                side_effect=AssertionError("page"),
            ),
            patch(
                "data.newsletter.historical.read_historical_data",
                side_effect=AssertionError("legacy cumulative data"),
            ),
            patch.object(Path, "mkdir", side_effect=AssertionError("write")),
        ):
            response = self.client.get(url)
        assert _files(self.runtime) == before
        return response.status_code, unescape(response.text)

    def test_old_review_keeps_unknown_and_creates_no_data(self) -> None:
        """Read a legacy draft without reconstructing missing lines."""
        review = _review()
        review["dyk_series"] = [{"date": "2025-12-31", "count": 777}]
        self._save_feature(review)
        status, text = self._get()
        assert status == HTTPStatus.OK
        assert _UNKNOWN in text
        assert _TREND not in text
        assert not (
            self.runtime / "data/parsed/newsletter/historical"
        ).exists()

    def test_retired_chart_routes_ignore_cached_assets(self) -> None:
        """Reject old charts, sources, descriptions and fonts."""
        directory = self.runtime / _OLD_CHARTS
        digest = "abcdef0123456789"
        name = "WPVG_Newsletter_202701_Feature_Graph_2_(zh-hk)_20261101"
        for asset in (
            f"Aranami-newsletter-202701-2-zh-hk-{digest}.py",
            f"Aranami-quality-2026-zh-hans-{digest}.svg",
            f"{digest}/{name}.png",
            f"{digest}/{name}.py",
            f"{digest}/{name}.wikitext",
            "newsletter-font.otf",
            "SourceHanSansHC-Regular.otf",
            "SourceHanSans.LICENSE",
        ):
            with self.subTest(asset=asset):
                path = directory / asset
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"retired asset")
                status, text = self._get(f"/newsletter/charts/{asset}")
                assert status == HTTPStatus.NOT_FOUND
                assert "retired asset" not in text

    def test_cumulative_import_and_images_leave_warm_page_intact(self) -> None:
        """Keep the draft cache independent of older providers."""
        self._save_feature()
        assert _UNKNOWN in self._get()[1]
        import_historical_data(self.runtime, seed=_seed())
        (self.runtime / _OLD_CHARTS).mkdir(parents=True)
        with patch.object(
            NewsletterDraftArchive,
            "read_feature",
            side_effect=AssertionError("expected cached annual draft"),
        ):
            status, text = self._get()
        assert status == HTTPStatus.OK
        assert _UNKNOWN in text
        assert _TREND not in text
        saved = self.archive.read_feature(_ISSUE, _DAY)
        assert saved["year_review"] == _review()

    def test_first_appearances_cannot_supply_annual_counts(self) -> None:
        """Do not turn old cumulative points into repeat appearances."""
        review = _review()
        review["dyk_series"] = [
            {"date": "2025-12-31", "count": 777},
            {"date": "2026-11-01", "count": 779},
        ]
        review["creation_years"] = [{"year": 2026, "count": 321}]
        review["creation_observed_at"] = _CLOCK.isoformat()
        self._save_feature(review)
        import_historical_data(self.runtime, seed=_seed())
        status, text = self._get()
        assert status == HTTPStatus.OK
        assert _UNKNOWN in text
        assert _TREND not in text

    def test_missing_creation_series_keeps_the_notice(self) -> None:
        """Avoid filling an archived draft with today's Article List."""
        review = _review()
        review["dyk_years"] = [{"year": 2026, "count": 13}]
        self._save_feature(review)
        status, text = self._get()
        assert status == HTTPStatus.OK
        assert _UNKNOWN in text
        assert _TREND not in text

    def test_saved_lines_ignore_corrupt_cumulative_history(self) -> None:
        """Render both series from the annual archive alone."""
        self._save_feature(_annual_review(_CLOCK, 31, 301))
        bundle = import_historical_data(self.runtime, seed=_seed())
        artifact_path(bundle.path, "figures.parquet").write_bytes(b"damaged")
        status, text = self._get()
        assert status == HTTPStatus.OK
        assert _trend_data(text) == {
            "years": [2025, 2026],
            "dyk": [36, 31],
            "articles": [290, 301],
        }

    def test_current_and_dated_full_issues_keep_their_series(self) -> None:
        """Use each observation's own counts and catalog timestamp."""
        facts = {
            "issue": _ISSUE.value,
            "period": "2026-10-01/2027-01-01",
            "updated_at": _CLOCK.isoformat(),
            "available": True,
            "observation_end": "2026-11-01",
            "complete": False,
            "overview": _COUNTS,
            "previous_overview": _COUNTS,
            "existing": dict.fromkeys(SUFFIXES),
            "sources": [],
            "year_review": _annual_review(_CLOCK, 31, 301),
        }
        data = {"issues": {_ISSUE.value: facts}}
        self.archive.save(data, generated_at=_CLOCK)
        later = _CLOCK + dt.timedelta(days=1)
        facts["updated_at"] = later.isoformat()
        facts["observation_end"] = later.date().isoformat()
        facts["year_review"] = _annual_review(later, 35, 307)
        save_observation(
            self.runtime / OBSERVATIONS_PATH,
            data,
            valid_newsletter,
        )
        for url, dyk, articles, observed in (
            ("/newsletter/?issue=2027-01&lang=en", 35, 307, "2026-10-31"),
            (_URL, 31, 301, "2026-10-30"),
        ):
            with self.subTest(url=url):
                status, text = self._get(url)
                assert status == HTTPStatus.OK
                assert _trend_data(text) == {
                    "years": [2025, 2026],
                    "dyk": [36, dyk],
                    "articles": [290, articles],
                }
                assert f"{observed} UTC" in text
                assert "各年新建條目和新條目推薦數推移" in text
