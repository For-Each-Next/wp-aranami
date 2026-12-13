"""Verify that Article List reads and caches selected chart history."""

# Test the literal punctuation in each localized tooltip.
# ruff: file-ignore[ambiguous-unicode-character-string]

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from starlette.testclient import TestClient

from data.articles import assessment_history, revision_timeline
from data.articles.assessment_history import AssessmentHistory, AssessmentSpan
from webservice.quality_analysis import assessment_color
from webservice.server import create_app

_PAGE = 71
_URL = f"/article-list/assessment-history/en/{_PAGE}.json"
_FIRST = dt.datetime(2008, 1, 1, tzinfo=dt.UTC)
_MID = dt.datetime(2010, 5, 6, tzinfo=dt.UTC)
_END = dt.datetime(2025, 12, 9, tzinfo=dt.UTC)


def _history(grade: str, checked_head: int = 101) -> AssessmentHistory:
    """Return a hidden interval followed by an observed grade."""
    return AssessmentHistory(
        page_id=_PAGE,
        talk_page_id=72,
        checked_head=checked_head,
        head_timestamp=_MID,
        observed_at=_END,
        parser_contract="1" * 64,
        spans=(
            AssessmentSpan(_FIRST, _MID, None, "hidden"),
            AssessmentSpan(_MID, _END, grade, "listed"),
        ),
    )


class ArticleAssessmentHistoryTests(TestCase):
    """Serve history only when a chart client asks for it."""

    def setUp(self) -> None:
        """Prepare a temporary runtime and read-only application."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.path = assessment_history.path_for(self.runtime, _PAGE)
        self.client = self.enterContext(TestClient(create_app(self.runtime)))

    def test_chart_data_revalidates_and_localizes_by_url(self) -> None:
        """Localize by URL and invalidate after a replacement."""
        assessment_history.commit(self.runtime, _history("典范"))
        with patch.object(
            assessment_history,
            "load",
            wraps=assessment_history.load,
        ) as load:
            response = self.client.get(_URL)
            assert response.status_code == HTTPStatus.OK
            assert response.json() == {
                "spans": [
                    {
                        "start": _MID.isoformat(),
                        "end": _END.isoformat(),
                        "grade": "FA",
                        "tooltip": (
                            "FA: May 6, 2010–present (15 years 7 months)"
                        ),
                    },
                ],
                "colors": {"FA": assessment_color("FA", "class")},
                "labels": {"FA": "FA"},
            }
            assert (
                response.headers["cache-control"]
                == "public, max-age=60, must-revalidate"
            )
            validator = {"If-None-Match": response.headers["etag"]}
            conditional = self.client.get(_URL, headers=validator)
            assert conditional.status_code == HTTPStatus.NOT_MODIFIED
            load.assert_called_once_with(self.runtime, _PAGE)
            translated = self.client.get(_URL.replace("/en/", "/zh-hant/"))
            assert translated.headers["content-language"] == "zh-Hant"
            assert translated.json()["labels"] != response.json()["labels"]
            assert set(translated.json()["labels"]) == {"FA"}
            assert translated.json()["spans"][0]["tooltip"] == (
                "典範：2010年5月6日至今（15年7個月）"
            )
            simplified = self.client.get(_URL.replace("/en/", "/zh-hans/"))
            assert simplified.json()["spans"][0]["tooltip"] == (
                "典范：2010年5月6日至今（15年7个月）"
            )
            assessment_history.commit(self.runtime, _history("优良", 102))
            replacement = self.client.get(_URL, headers=validator)
            assert replacement.status_code == HTTPStatus.OK
            assert replacement.headers["etag"] != response.headers["etag"]
            assert replacement.json()["spans"][0]["grade"] == "GA"

    def test_missing_history_does_not_scan_or_hide_future_data(self) -> None:
        """Recognize a new saved result after an empty response."""
        with patch("pywikibot.Site", side_effect=AssertionError("sources")):
            before = self.client.get(_URL)
            assert before.json() == {"spans": [], "colors": {}, "labels": {}}
            assert not self.path.exists()
            assessment_history.commit(self.runtime, _history("优良"))
            assert self.client.get(_URL).json()["spans"]
        assert (
            self.client.get(_URL.replace("/en/", "/fr/")).status_code
            == HTTPStatus.NOT_FOUND
        )
        assert (
            self.client.get(_URL + "?lang=en").status_code
            == HTTPStatus.NOT_FOUND
        )

    def test_revision_observations_refresh_the_chart(self) -> None:
        """Refresh prose while keeping edits and exact grade spans."""
        history = _history("Unassessed")
        assessment_history.commit(
            self.runtime,
            replace(
                history,
                spans=(
                    AssessmentSpan(_FIRST, _MID, None, "not-listed"),
                    history.spans[-1],
                ),
            ),
        )
        created = dt.datetime(2007, 5, 6, tzinfo=dt.UTC).isoformat()
        timeline = {
            "created_at": created,
            "years": [{"year": 2007, "edits": 6}],
            "sizes": [{"at": created, "bytes": 1234}],
        }
        source = revision_timeline.path_for(self.runtime, _PAGE)
        source.parent.mkdir(parents=True, exist_ok=True)
        source.touch()
        with patch.object(
            revision_timeline, "load", return_value=timeline.copy()
        ):
            before = self.client.get(_URL)
        headers = {"If-None-Match": before.headers["etag"]}
        revision_timeline.prose_path_for(self.runtime, _PAGE).touch()
        measured = {**timeline, "prose": [{"at": created, "count": 567}]}
        with patch.object(revision_timeline, "load", return_value=measured):
            fresh = self.client.get(_URL, headers=headers)
        assert fresh.status_code == HTTPStatus.OK
        data = fresh.json()
        assert data["spans"] == before.json()["spans"]
        assert data["spans"][0] == {
            "start": _FIRST.isoformat(),
            "end": _MID.isoformat(),
            "grade": "not-listed",
            "tooltip": (
                "No project banner: Jan 1, 2008–May 6, 2010 (2 years 4 months)"
            ),
        }
        assert data["spans"][1]["grade"] == "Unassessed"
        assert data["colors"]["not-listed"] == "transparent"
        assert data["labels"]["not-listed"] == "No project banner"
        assert data["colors"]["Unassessed"] == assessment_color(
            "Unassessed",
            "class",
        )
        assert data["years"] == timeline["years"]
        assert data["prose"] == measured["prose"]
        assert "sizes" not in data
