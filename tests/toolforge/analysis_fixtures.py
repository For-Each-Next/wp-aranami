"""Build saved quality metrics for responsive browser checks."""

from __future__ import annotations

import datetime as dt
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

import polars as pl

from data.articles import (
    assessment_history,
    current_authorship,
    current_quality,
    quality_analysis as store,
    revision_timeline,
)
from data.articles.prose_measurements import ZH_LIST_GRADES
from shared.assessment_profiles import assessment_profile


def saved_analysis_fixture(
    now: dt.datetime,
    *,
    all_grades: bool = False,
    runtime: Path | None = None,
) -> dict:
    """Prepare real Parquet summaries with long, zero and unknown rows.

    Args:
        now: Shared aware UTC observation clock for these fixtures.
        all_grades: Select the complete universal-grade report preset.
        runtime: Retain fixture sources here for local chart requests;
            omit to remove them when this function returns.

    Returns:
        A complete saved-data report with enough rows for pagination.
    """
    grades = store.GRADES
    importance = ("Top", "High", "Mid", "Low", "Unknown")
    rows = []
    for index in range(1, 49):
        measured = index % 7 != 0
        words = index * 131 if index % 9 else 0
        listed = now.date() - dt.timedelta(days=index * 19)
        rows.append({
            "page_id": index,
            "title": "LongUnbrokenAnalysisArticleIdentifier" * 5
            if index == 1
            else f"分析条目_Analysis_article_{index}",
            "grade": grades[(index - 1) % len(grades)],
            "importance": importance[(index - 1) % len(importance)],
            "article_revision_id": 1000 + index,
            "talk_page_id": 2000 + index,
            "talk_revision_id": 3000 + index,
            "source_bytes": words * 10 + 1000,
            "listed_date": listed if index % 5 else None,
            "listed_oldid": 4000 + index if index % 5 else None,
            "listed_review_link": "Wikipedia:优良条目候选#Browser fixture"
            if index % 3 == 0
            else None,
            "observed_at": now,
            "measurement_contract": "responsive-fixture:1",
            "prose_words": words if measured else None,
            "prose_characters": words if measured else None,
            "prose_bytes": words * 4 if measured else None,
            "measured_at": now if measured else None,
            "attempted_at": now,
        })
    context = TemporaryDirectory() if runtime is None else nullcontext(runtime)
    with context as directory:
        runtime = Path(directory)
        frame = pl.DataFrame(rows, schema=store.ARTICLE_SCHEMA)
        store.checkpoint(
            runtime,
            members=frame,
            updates=frame,
            observed_at=now,
        )
        _save_banner_dates(runtime, rows, now)
        b_members, evidence = _authorship_rows(rows, now)
        current_authorship.checkpoint(
            runtime,
            members=pl.DataFrame(
                b_members,
                schema=current_authorship.MEMBER_SCHEMA,
            ),
            targets=(
                frame.rename({"article_revision_id": "revision_id"}).select(
                    list(current_authorship.TARGET_SCHEMA)
                )
            ),
            evidence=pl.DataFrame(
                evidence,
                schema=current_authorship.EVIDENCE_SCHEMA,
            ),
            editors=pl.DataFrame(
                [
                    {
                        "page_id": rows[0]["page_id"],
                        "revision_id": rows[0]["article_revision_id"],
                        "public_editors": [
                            "192.0.2.1",
                            "Author_A",
                            "Author_B",
                            "Boundary_Editor",
                            "Past Editor",
                        ],
                        "edit_counts": [2, 3, 4, 5, 6],
                    },
                ],
                schema=current_authorship.EDITOR_SCHEMA,
            ),
        )
        revision_timeline.commit(
            runtime,
            pl.DataFrame(
                [
                    *(
                        {
                            "page_id": 1,
                            "year": year,
                            "edits": count,
                            "days": [
                                {
                                    "day": dt.date(year, month, 1),
                                    "edits": edits,
                                }
                                for month, edits in ((1, 1), (6, count - 1))
                                if edits
                            ],
                            "first_edit": dt.datetime(
                                year, 1, 1, tzinfo=dt.UTC
                            ),
                            "last_edit": dt.datetime(
                                year, 6 if count > 1 else 1, 1, tzinfo=dt.UTC
                            ),
                            "head": rows[0]["article_revision_id"],
                            "maximum_id": rows[0]["article_revision_id"],
                            "after": 0,
                        }
                        for year, count in ((2007, 1), (2008, 500), (2010, 2))
                    ),
                    *(
                        {
                            "page_id": row["page_id"],
                            "year": date.year,
                            "edits": 1,
                            "days": [{"day": date, "edits": 1}],
                            "first_edit": dt.datetime.combine(
                                date,
                                dt.time.min,
                                dt.UTC,
                            ),
                            "last_edit": dt.datetime.combine(
                                date,
                                dt.time.min,
                                dt.UTC,
                            ),
                            "head": row["article_revision_id"],
                            "maximum_id": row["article_revision_id"],
                            "after": 0,
                        }
                        for row in rows[1:]
                        if (date := row["listed_date"]) is not None
                    ),
                ],
                schema=revision_timeline.UPDATE_SCHEMA,
            ),
            checked_at=now,
        )
        assert current_quality.refresh_saved_quality(runtime)
        return current_quality.read_current_quality(
            runtime,
            all_grades=all_grades,
        )


def _save_banner_dates(
    runtime: Path,
    rows: list[dict],
    now: dt.datetime,
) -> None:
    """Retain exact talk histories for the fixture's reviewed grades."""
    classes = {
        label.code: label.raw_value
        for label in assessment_profile("zhwiki", "电子游戏").classes
        if label.code in store.QUALITY_GRADES
    }
    for row in rows:
        if row["grade"] not in classes or row["listed_date"] is None:
            continue
        entry = dt.datetime.combine(row["listed_date"], dt.time(), dt.UTC)
        if row["page_id"] == 1:
            # Exercise the indicator for a different milestone date.
            entry -= dt.timedelta(days=1)
        assessment_history.commit(
            runtime,
            assessment_history.AssessmentHistory(
                row["page_id"],
                row["talk_page_id"],
                row["talk_revision_id"],
                entry,
                now,
                "a" * 64,
                (
                    assessment_history.AssessmentSpan(
                        entry - dt.timedelta(days=1),
                        entry,
                        None,
                        "not-listed",
                    ),
                    assessment_history.AssessmentSpan(
                        entry,
                        now,
                        classes[row["grade"]],
                        "listed",
                    ),
                ),
            ),
        )


def _authorship_rows(
    rows: list[dict],
    now: dt.datetime,
) -> tuple[list, list]:
    """Prepare exact-current attribution for the browser fixtures.

    Returns:
        Lower-grade assessment records and current-revision evidence.
    """
    b_members, evidence = [], []
    for row in rows:
        if row["listed_date"] is None:
            continue
        primary = "B_Editor" if row["grade"] in {"B", "BL"} else "Author_A"
        contributors = [
            {
                "editor": "1",
                "name": primary,
                "tokens": 50,
                "bytes": 500,
                "characters": 500,
                "prose_characters": 500,
                "raw_bytes": 550,
                "share": 0.50,
            },
            {
                "editor": "2",
                "name": "Author_B",
                "tokens": 25,
                "bytes": 250,
                "characters": 100,
                "prose_characters": 100,
                "raw_bytes": 280,
                "share": 0.25,
            },
            {
                "editor": "3",
                "name": "Boundary_Editor",
                "tokens": 10,
                "bytes": 100,
                "characters": 40,
                "prose_characters": 40,
                "raw_bytes": 110,
                "share": 0.10,
            },
            {
                "editor": "0|192.0.2.1",
                "name": None,
                "tokens": 15,
                "bytes": 150,
                "characters": 60,
                "prose_characters": 60,
                "raw_bytes": 160,
                "share": 0.15,
            },
        ]
        cutoff = dt.datetime.combine(
            row["listed_date"] + dt.timedelta(days=1),
            dt.time(tzinfo=dt.UTC),
        )
        creation = cutoff - dt.timedelta(days=30)
        common = {
            "page_id": row["page_id"],
            "eligible_bytes": 1000,
            "creation_revision": 500 + row["page_id"],
            "fetched_at": now,
            "contributors": contributors,
        }
        if row["grade"] not in store.QUALITY_GRADES:
            b_members.append({
                "page_id": row["page_id"],
                "revision_id": row["article_revision_id"],
                "title": row["title"],
                "grade": row["grade"],
                "observed_at": now,
                "article_timestamp": cutoff,
                "banner_contract": "browser-fixture:1",
                "talk_page_id": row["talk_page_id"],
                "talk_revision": row["talk_revision_id"],
                "listing_talk_revision": 1900 + row["page_id"],
                "listing_timestamp": cutoff,
            })
        evidence.append({
            **common,
            "revision_id": row["article_revision_id"],
            "contract": (
                current_authorship.LIST_CONTRACT
                if row["grade"] in ZH_LIST_GRADES
                else current_authorship.CONTRACT
            ),
            "revision_timestamp": cutoff,
            "creation_timestamp": creation,
        })
    return b_members, evidence
