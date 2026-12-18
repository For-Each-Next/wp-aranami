"""Refresh quarterly creations using each day's surviving page IDs."""

# Preserve exact calendar totals and Chinese prose in offline fixtures.
# ruff: file-ignore[ambiguous-unicode-character-string, magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
from copy import deepcopy
from unittest import TestCase

import mwparserfromhell

from data.newsletter.schema import valid_newsletter
from newsletter.test_newsletter_data import Reader, creation_rows
from shared.newsletter import GRAPH, Issue
from tasks.zhwiki.newsletter.collection import collect_source_facts
from updater.services.newsletter import render_issue

_ISSUE = Issue(2027, 1)
_OCTOBER = dt.datetime(2026, 10, 1, tzinfo=dt.UTC)
_NOVEMBER = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
_DECEMBER = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)


def _chart_counts(text: str) -> dict[str, int]:
    """Parse the sole quarterly pie in the announcement.

    Returns:
        Counts by the original article and list grades.
    """
    (chart,) = (
        template
        for template in mwparserfromhell.parse(text).filter_templates()
        if template.name.strip() == GRAPH
    )
    assert chart.get("1").value == "new_articles"
    return json.loads(str(chart.get("data").value))


class TestDailyNewArticleRefresh(TestCase):
    """Compare each draft with its own dated membership observation."""

    @staticmethod
    def test_monthly_prose_and_pie_share_the_same_cohort() -> None:
        """Reproduce 41, 49 and 18 articles with two unassessed."""
        captured = dt.datetime(2026, 12, 16, 0, 3, 11, 321, tzinfo=dt.UTC)
        rows = (
            [("C", _OCTOBER)] * 40
            + [("Unassessed", _OCTOBER)]
            + [("Start", _NOVEMBER)] * 46
            + [("List", _NOVEMBER)] * 3
            + [("Stub", _DECEMBER)] * 17
            + [("Unassessed", _DECEMBER)]
        )
        reader = Reader()
        result = collect_source_facts(
            reader,
            now=captured.replace(hour=13),
            current_observed_at=captured,
            creations=creation_rows(
                *((page, *row) for page, row in enumerate(rows, start=1))
            ),
        )
        assert valid_newsletter(result)
        facts = result["issues"][_ISSUE.value]
        data = facts["new_pages_data"]
        assert data == facts["year_review"]["new_pages_quarters"][-1]
        assert data["total"] == 108
        assert data["grades"]["Unassessed"] == 2
        assert [month["count"] for month in data["months"]] == [41, 49, 18]
        assert data["source_observed_at"] == captured.isoformat()
        assert data["grades_observed_at"] == captured.isoformat()
        assert facts["updated_at"] == captured.isoformat()
        assert not any(
            title.startswith("WikiProject:电子游戏/新进条目")
            for title, _ in reader.calls
        )
        text = render_issue(_ISSUE, facts)["pages"][2]["text"]
        assert "截至2026年12月15日" in text
        assert "2026年第四季度，專題共新進條目108篇。其中：" in text
        assert "* 10月計41篇，其中丙級40篇、未評級1篇。" in text
        assert "* 11月計49篇，其中初級49篇。" in text
        assert "* 12月計18篇，其中小作品級17篇、未評級1篇。" in text
        assert _chart_counts(text) == {
            "C": 40,
            "Start": 46,
            "List": 3,
            "Stub": 17,
            "Unassessed": 2,
        }

    @staticmethod
    def test_completed_day_advances_counts_without_changing_prior() -> None:
        """Move November from unobserved to one completed day."""
        creations = creation_rows(
            (1, "B", _OCTOBER),
            (2, "GA", _NOVEMBER),
        )
        prior = collect_source_facts(
            Reader(), now=_NOVEMBER, creations=creations
        )
        retained = deepcopy(prior)
        now = _NOVEMBER.replace(day=2)
        current = collect_source_facts(
            Reader(), now=now, creations=creations, prior_facts=prior
        )
        before = prior["issues"][_ISSUE.value]["new_pages_data"]
        assert before["months"][1]["count"] is None
        facts = current["issues"][_ISSUE.value]
        data = facts["new_pages_data"]
        assert data["months"][1]["count"] == 1
        assert data["months"][2]["count"] is None
        assert data["grades"] == {"B": 1, "GA": 1}
        assert data["observation_end"] == "2026-11-02"
        assert valid_newsletter(current)
        text = render_issue(_ISSUE, facts)["pages"][2]["text"]
        assert "11月計1篇" in text
        assert "截至2026年11月1日" in text
        assert _chart_counts(text) == data["grades"]
        assert prior == retained

    @staticmethod
    def test_active_closed_quarter_tracks_deletions_and_late_members() -> None:
        """Recount an active January draft using current grades."""
        january = dt.datetime(2027, 1, 1, tzinfo=dt.UTC)
        prior = collect_source_facts(
            Reader(),
            now=january,
            creations=creation_rows(
                (1, "B", _OCTOBER),
                (2, "Stub", _NOVEMBER),
                (3, "Unassessed", _DECEMBER),
            ),
        )
        assert prior["issues"][_ISSUE.value]["new_pages_data"]["total"] == 3
        retained = deepcopy(prior)
        # Two pages leave, one gets a new grade, and an existing page
        # joins the project. The January page belongs to the next issue.
        now = january.replace(day=5)
        current = collect_source_facts(
            Reader(),
            now=now,
            creations=creation_rows(
                (2, "GA", _NOVEMBER),
                (4, "C", _DECEMBER),
                (5, "FA", january),
            ),
            prior_facts=prior,
        )
        assert valid_newsletter(current)
        facts = current["issues"][_ISSUE.value]
        data = facts["new_pages_data"]
        assert data == facts["year_review"]["new_pages_quarters"][-1]
        assert data["observation_end"] == "2027-01-01"
        assert data["source_observed_at"] == now.isoformat()
        assert data["grades_observed_at"] == now.isoformat()
        assert data["total"] == 2
        assert data["grades"] == {"GA": 1, "C": 1}
        assert [month["count"] for month in data["months"]] == [0, 1, 1]
        assert current["issues"]["2027-04"]["new_pages_data"]["grades"] == {
            "FA": 1
        }
        text = render_issue(_ISSUE, facts)["pages"][2]["text"]
        assert "* 10月計0篇。" in text
        assert "* 11月計1篇，其中優良級1篇。" in text
        assert "* 12月計1篇，其中丙級1篇。" in text
        assert _chart_counts(text) == data["grades"]
        assert prior == retained

    @staticmethod
    def test_unavailable_observation_and_true_zero_have_no_pie() -> None:
        """Keep unavailable evidence distinct from an observed zero."""
        for creations in (None, creation_rows()):
            result = collect_source_facts(
                Reader(),
                now=_DECEMBER,
                creations=creations,
            )
            assert valid_newsletter(result)
            facts = result["issues"][_ISSUE.value]
            data = facts["new_pages_data"]
            text = render_issue(_ISSUE, facts)["pages"][2]["text"]
            assert GRAPH not in text
            if creations is None:
                assert data is None
                assert "專題共新進條目0篇" not in text
            else:
                assert data["total"] == 0
                assert "專題共新進條目0篇" in text
