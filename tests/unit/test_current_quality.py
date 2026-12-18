"""Verify current quality cohorts and saved attribution ranges."""

# Protocol identities and counts are deliberate fixture literals.
# ruff: file-ignore[magic-value-comparison,private-member-access]
# ruff: file-ignore[pytest-unittest-raises-assertion] - The suite uses unittest.

from __future__ import annotations

import datetime as dt
import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

import polars as pl

from data.articles import (
    assessment_history,
    authorship_store,
    current_authorship,
    current_quality as store,
    history_store,
    quality_analysis,
    quality_authors,
    quality_details,
    quality_selection,
    rating_history,
    revision_timeline,
)
from data.revision_invalidations import notify
from webservice import quality_directory
from webservice.pages import render_quality_analysis
from webservice.presentation import Interface
from webservice.quality_analysis import (
    article_rows,
    catalog_article,
    main_author_directory,
)

_NOW = dt.datetime(2026, 11, 14, 12, tzinfo=dt.UTC)
_DAY = dt.date(2020, 1, 2)
_CUTOFF = dt.datetime(2020, 1, 3, tzinfo=dt.UTC)
_CREATION = dt.datetime(2019, 1, 1, tzinfo=dt.UTC)


def _contributors(
    values: tuple[tuple[str, str | None, int], ...],
) -> list[dict]:
    """Prepare exact byte shares with registered and anonymous editors.

    Returns:
        Typed contributor records with shares of a 10,000-byte source.
    """
    return [
        {
            "editor": editor,
            "name": name,
            "tokens": size,
            "bytes": size * 100,
            "characters": size * 40,
            "prose_characters": size * 40,
            "raw_bytes": size * 100 + 100,
            "share": size / 100,
        }
        for editor, name, size in values
    ]


def _articles() -> pl.DataFrame:
    """Prepare three current quality pages and one optional B article.

    Returns:
        Exact current-body metrics with independently retained listings.
    """
    return pl.DataFrame(
        [
            {
                "page_id": page_id,
                "title": f"Game {page_id}",
                "grade": grade,
                "importance": importance,
                "article_revision_id": page_id + 100,
                "talk_page_id": page_id + 200,
                "talk_revision_id": page_id + 300,
                "source_bytes": 1000,
                "listed_date": _DAY,
                "listed_oldid": page_id + 50,
                "listed_review_link": "#Review",
                "observed_at": _NOW,
                "measurement_contract": "weighted-character-fixture",
                "prose_words": None,
                "prose_characters": characters,
                "prose_bytes": 300 if characters is not None else None,
                "measured_at": _NOW if characters is not None else None,
                "attempted_at": _NOW,
            }
            for page_id, grade, importance, characters in (
                (1, "GA", "Top", 100),
                (2, "B", "Low", 200),
                (3, "FA", "High", None),
                (4, "FL", "Unknown", 0),
            )
        ],
        schema=quality_analysis.ARTICLE_SCHEMA,
    )


def _evidence() -> pl.DataFrame:
    """Retain exact contributor proofs and one older revision.

    Returns:
        Exact saved sources without requiring source collection.
    """
    return pl.DataFrame(
        [
            {
                "page_id": page_id,
                "revision_id": revision,
                "contract": current_authorship.CONTRACT,
                "eligible_bytes": 10_000,
                "creation_revision": page_id + 10,
                "revision_timestamp": _CUTOFF,
                "creation_timestamp": _CREATION,
                "fetched_at": _NOW,
                "contributors": _contributors(contributors),
            }
            for page_id, revision, contributors in (
                (
                    1,
                    101,
                    (("1", "Alice", 60), ("2", "Bob", 30), ("0|IP", None, 10)),
                ),
                (1, 51, (("2", "Bob", 100),)),
                (
                    2,
                    102,
                    (("1", "Alice", 70), ("2", "Bob", 20), ("0|IP", None, 10)),
                ),
                (
                    4,
                    104,
                    (("1", "Alice", 34), ("2", "Bob", 33), ("0|IP", None, 33)),
                ),
            )
        ],
        schema=current_authorship.EVIDENCE_SCHEMA,
    )


def _banner_history(
    page_id: int,
    grade: str,
    entry: dt.datetime,
) -> assessment_history.AssessmentHistory:
    """Build exact talk spans with a known previous absence.

    Returns:
        A checked history saved after the article observation.
    """
    observed = _NOW + dt.timedelta(minutes=1)
    return assessment_history.AssessmentHistory(
        page_id,
        page_id + 200,
        page_id + 300,
        _NOW,
        observed,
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
                observed,
                grade,
                "listed",
            ),
        ),
    )


def _b_tables() -> dict[str, pl.DataFrame]:
    """Prepare one exact B cutoff with a saved attribution proof.

    Returns:
        Complete owner tables whose article and talk identities agree.
    """
    members = pl.DataFrame(
        [
            {
                "page_id": 2,
                "revision_id": 52,
                "title": "Game 2",
                "grade": "B",
                "observed_at": _NOW,
                "article_timestamp": _CUTOFF - dt.timedelta(seconds=1),
                "banner_contract": "fixture",
                "talk_page_id": 202,
                "talk_revision": 302,
                "listing_talk_revision": 250,
                "listing_timestamp": _CUTOFF,
            },
        ],
        schema=current_authorship.MEMBER_SCHEMA,
    )
    evidence = pl.DataFrame(
        [
            {
                "page_id": 2,
                "revision_id": 52,
                "contract": current_authorship.CONTRACT,
                "eligible_bytes": 10_000,
                "revision_timestamp": _CUTOFF - dt.timedelta(seconds=1),
                "creation_revision": 12,
                "creation_timestamp": _CREATION,
                "fetched_at": _NOW,
                "contributors": _contributors((
                    ("1", "Alice", 70),
                    ("2", "Bob", 20),
                    ("0|IP", None, 10),
                )),
            },
        ],
        schema=current_authorship.EVIDENCE_SCHEMA,
    )
    return {
        "members": members,
        "evidence": evidence,
        "attempts": pl.DataFrame(schema=current_authorship.ATTEMPT_SCHEMA),
    }


def _activity() -> pl.DataFrame:
    """Prepare saved public-edit times independently of listing dates.

    Returns:
        Two ordinary activity observations.
    """
    return pl.DataFrame(
        [
            {
                "name": name,
                "last_active": _NOW - dt.timedelta(days=1),
                "observed_at": _NOW,
            }
            for name in ("Alice", "Bob")
        ],
        schema=quality_authors.ACTIVITY_SCHEMA,
    )


def _selected_tables(
    payload: dict,
    *,
    all_grades: bool = False,
) -> dict[str, pl.DataFrame]:
    """Decode one prepared default for focused projection assertions.

    Returns:
        Tables selected from the shared catalog payload.
    """
    return {
        name: pl.DataFrame(rows)
        for name, rows in payload["defaults"][int(all_grades)].items()
        if name in store._SCHEMAS
    }


def _publish_coverage(
    runtime: Path,
    members: pl.DataFrame,
    clock: dt.datetime,
    *,
    confirmed: bool = True,
) -> None:
    """Commit an article fixture with its optional membership clock."""
    rows = members.with_columns(pl.lit(clock).alias("observed_at"))
    quality_analysis.checkpoint(
        runtime, members=rows, updates=rows, observed_at=clock
    )
    with patch.object(
        store.project_base,
        "observed_at",
        return_value=clock if confirmed else None,
    ):
        assert store.refresh_saved_quality(runtime)


class AssessmentClockTests(TestCase):
    """Bind assessment output to the source query completion."""

    @staticmethod
    def test_earlier_assessment_keeps_the_replica_snapshot_time() -> None:
        """Persist the Replica clock through later source processing."""
        acquired = _NOW - dt.timedelta(hours=2)
        history = _banner_history(1, "優良", _CUTOFF)
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=_articles(),
                observed_at=_NOW,
            )
            assessment_history.commit(runtime, history)
            assessment_history.save_backfill(
                runtime,
                pl.DataFrame(
                    [
                        (
                            1,
                            201,
                            301,
                            history.parser_contract,
                            True,
                            acquired,
                            None,
                        ),
                    ],
                    schema=assessment_history.BACKFILL_SCHEMA,
                    orient="row",
                ),
            )
            assert store.refresh_saved_quality(runtime)
            saved = store.read_current_quality(runtime)
            assert saved["analysis"]["coverage"]["dated"] == 1
            assert saved["analysis"]["observed_at"] == _NOW.isoformat()
            assert saved["authorship"]["observed_at"] == _NOW.isoformat()

    @staticmethod
    def test_new_ga_head_updates_coverage_without_changing_source_time() -> (
        None
    ):
        """Count newly proved banner dates on the same cohort."""
        parsed = _NOW + dt.timedelta(minutes=4)
        history = _banner_history(1, "優良", _CUTOFF)
        members = (
            _articles()
            .filter(pl.col("page_id") == 1)
            .with_columns(
                pl.lit(501, dtype=pl.Int64).alias("talk_revision_id"),
            )
        )
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=members,
                observed_at=_NOW,
            )
            assessment_history.commit(runtime, history)
            assert store.refresh_saved_quality(runtime)
            before = store.read_current_quality(runtime)["analysis"]
            assert before["coverage"]["dated"] == 0
            assert before["observed_at"] == _NOW.isoformat()
            assessment_history.commit(
                runtime,
                replace(history, checked_head=501, parsed_at=parsed),
            )
            assert store.refresh_saved_quality(runtime)
            after = store.read_current_quality(runtime)["analysis"]
            assert after["coverage"]["dated"] == 1
            assert after["observed_at"] == before["observed_at"]


class CreatorProjectionTests(TestCase):
    """Read contributor metadata at the verified article head."""

    @staticmethod
    def test_daily_breakdown_matches_visible_head() -> None:
        """Distinguish measured, empty, stale and pending origins."""
        current, older, stale, pending = _evidence().to_dicts()
        stale["revision_id"] -= 1
        for row in (current, older, stale):
            row["contribution_days"] = [
                {
                    "editor": item["editor"],
                    "day": _CREATION.date(),
                    "prose_characters": item["prose_characters"],
                    "raw_bytes": item["raw_bytes"],
                }
                for item in row["contributors"]
                if item["name"] is not None
            ]
        current["contribution_days"][0]["raw_bytes"] -= 100
        current["contribution_days"].insert(
            0,
            {
                "editor": "1",
                "day": _CUTOFF.date(),
                "prose_characters": 0,
                "raw_bytes": 100,
            },
        )
        anonymous = {
            **current,
            "page_id": 3,
            "revision_id": 103,
            "contributors": _contributors((("0|IP", None, 100),)),
            "contribution_days": [],
        }
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=_articles(), observed_at=_NOW
            )
            current_authorship.checkpoint(
                runtime,
                evidence=pl.DataFrame(
                    [current, older, stale, anonymous, pending],
                    schema=current_authorship.EVIDENCE_SCHEMA,
                ),
            )
            assert store.refresh_saved_quality(runtime)
            metadata = store.read_current_quality(runtime)["analysis"][
                "article_metadata"
            ]
            assert metadata["1"]["contribution_days"] == {
                "Alice": [["2019-01-01", 2400, 6000], ["2020-01-03", 0, 100]],
                "Bob": [["2019-01-01", 1200, 3100]],
            }
            assert "contribution_days" not in metadata.get("2", {})
            assert metadata["3"]["contribution_days"] == {}
            assert "contribution_days" not in metadata.get("4", {})
            current_authorship.invalidate_history(runtime, {1})
            assert store.refresh_saved_quality(runtime)
            metadata = store.read_current_quality(runtime)["analysis"][
                "article_metadata"
            ]
            assert "contribution_days" not in metadata.get("1", {})

    @staticmethod
    def test_saved_creators_only_describe_exact_article_heads() -> None:
        """Project the creator from the matching saved revision."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=_articles(), observed_at=_NOW
            )
            current_authorship.save_creators(
                runtime,
                pl.DataFrame(
                    [
                        (1, 101, "Original", _NOW),
                        (2, 98, "Previous head", _NOW),
                        (3, 103, None, _NOW),
                    ],
                    schema=current_authorship.CREATOR_SCHEMA,
                    orient="row",
                ),
            )
            assert store.refresh_saved_quality(runtime)
            metadata = store.read_current_quality(runtime, all_grades=True)[
                "analysis"
            ]["article_metadata"]
            assert metadata["1"]["creator"] == "Original"
            assert "creator" not in metadata.get("2", {})
            assert "creator" not in metadata.get("3", {})


class CurrentQualityTests(TestCase):
    """Keep every section bound to the same selected current pages."""

    @staticmethod
    def test_publish_uses_newly_saved_rating_dates() -> None:
        """Publish proved dates and cutoffs from the same pass."""
        articles = _articles().with_columns(
            pl.col("grade").replace({"FA": "C", "FL": "Unassessed"}),
            *(
                pl
                .when(pl.col("page_id") == 1)
                .then(pl.col(field))
                .alias(field)
                for field in (
                    "listed_date",
                    "listed_oldid",
                    "listed_review_link",
                )
            ),
        )
        acquired = _NOW + dt.timedelta(minutes=1)
        ranges = pl.DataFrame(
            [
                {
                    "page_id": page_id,
                    "talk_page_id": page_id + 200,
                    "scanned_talk_rev_id": talk_revision,
                    "class": grade,
                    "title": f"Game {page_id}",
                    "parser_version": "fixture",
                    "observed_at": acquired,
                    "attempted_at": acquired,
                    "banner_entry_talk_rev_id": 250,
                    "banner_entry_timestamp": _CUTOFF,
                    "banner_transition_status": status,
                    "banner_prior_talk_rev_id": prior,
                    "expected_revision": prior or 0,
                    "reason": reason,
                }
                for page_id, talk_revision, grade, status, prior, reason in (
                    (2, 302, "乙", "proven", 249, "contiguous_transition"),
                    (3, 300, "丙", "proven", 249, "contiguous_transition"),
                    (4, 304, "未评", "partial", None, "earliest_visible"),
                )
            ],
            schema=rating_history.INFERENCE_SCHEMA,
        )
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=articles,
                observed_at=_NOW,
            )
            rating_history.checkpoint(
                runtime,
                members=ranges.select(*rating_history.MEMBER_SCHEMA),
                update=ranges,
            )
            authorship = _b_tables()
            current_authorship.checkpoint(
                runtime,
                members=authorship["members"],
                evidence=authorship["evidence"],
            )
            assert store.refresh_saved_quality(runtime)
            analysis = store.read_current_quality(runtime, all_grades=True)[
                "analysis"
            ]
            rows = {
                article["page_id"]: article for article in analysis["articles"]
            }
            assert analysis["coverage"]["dated"] == 2
            assert analysis["observed_at"] == _NOW.isoformat()
            assert rows[1]["listed_date"] == _DAY.isoformat()
            assert rows[1]["assessment_date"] is None
            assert rows[1]["listed_review_link"] == "#Review"
            assert rows[2]["listed_date"] == _CUTOFF.date().isoformat()
            assert rows[2]["listed_oldid"] == 52
            assert rows[3]["listed_date"] is None
            assert rows[4]["listed_date"] == _CUTOFF.date().isoformat()
            assert rows[4]["assessment_date"] == _CUTOFF.date().isoformat()
            assert rows[4]["grade"] == "Unassessed"
            assert rows[4]["creation_year"] is None
            assert sum(row["pages"] for row in analysis["years"]) == 0
            assert rows[4]["listed_oldid"] is None
            metadata = analysis["article_metadata"]
            assert metadata["3"]["date_status"] == "pending"
            assert "date_status" not in metadata.get("2", {})

    @staticmethod
    def test_ten_percent_evidence_survives_saved_projection_and_html() -> None:
        """Retain the inclusive dialog threshold through storage."""
        evidence = _evidence().with_columns(
            pl
            .when(pl.col("revision_id") == 101)
            .then(
                pl.lit(
                    _contributors((
                        ("3", "Boundary", 10),
                        ("1", "Alice", 50),
                        ("4", "Minor", 5),
                        ("2", "Bob", 35),
                    )),
                    dtype=_evidence().schema["contributors"],
                ),
            )
            .otherwise(pl.col("contributors"))
            .alias("contributors"),
        )
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=_articles(),
                observed_at=_NOW,
            )
            current_authorship.checkpoint(
                runtime,
                evidence=evidence,
            )
            quality_authors.save_activity(
                runtime / quality_authors.ACTIVITY_PATH,
                _activity(),
            )
            assert store.refresh_saved_quality(runtime)
            saved = store.read_current_quality(runtime)
            selection = saved["analysis"]["selection"]
            article = next(
                row for row in selection["articles"] if row["page_id"] == 1
            )
            assert [
                editor["name"] for editor in article["authorship_editors"]
            ] == ["Alice", "Bob", "Boundary"]
            assert [
                editor["bytes"] for editor in article["authorship_editors"]
            ] == [5_000, 3_500, 1_000]
            assert set(article) == set(store.ARTICLE_SCHEMA)
            assert article["authorship_summary"] == {
                "other": {
                    "editors": 1,
                    "prose_characters": 200,
                    "raw_bytes": 600,
                    "bytes": 500,
                },
                "total": {
                    "editors": 4,
                    "prose_characters": 4000,
                    "raw_bytes": 10400,
                    "bytes": 10000,
                },
            }
            authors = main_author_directory(
                selection["articles"],
                selection["authors"],
            )
            bob = next(author for author in authors if author["name"] == "Bob")
            assert [item["page_id"] for item in bob["articles"]] == [1]
            assert bob["credit"] == 1
            output = render_quality_analysis(
                saved,
                None,
                None,
                "en",
                _NOW,
                resources={},
            )
            popup = output.split('id="quality-article-1-authorship"', 1)[1]
            popup = popup.split("</dialog>", 1)[0]
            assert ">Boundary</a>" in popup
            assert ">10.0%</td>" in popup
            assert 'title="1\N{THIN SPACE}100">2<small' in popup
            assert (
                '>0.4<small class="analysis-unit" data-unit="k chars">'
                in popup
            )
            assert '<td class="analysis-number">-</td>' in popup
            assert '<td class="analysis-number">Total</td>' in popup
            assert '<th scope="row">1 other editor</th>' in popup
            assert '<th scope="row"><strong>4 editors</strong></th>' in popup
            assert "<tfoot" not in popup
            assert ">Minor</a>" not in popup

    @staticmethod
    def test_hidden_content_owner_is_counted_only_in_measurements() -> None:
        """Preserve virtual bytes without exposing an identity."""
        owner = authorship_store.HIDDEN_EDITOR
        evidence = _evidence().filter(pl.col("revision_id") == 101)
        evidence = evidence.with_columns(
            pl.lit(
                _contributors((("1", "Alice", 70), (owner, None, 30))),
                dtype=evidence.schema["contributors"],
            ).alias("contributors")
        )
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=_articles(), observed_at=_NOW
            )
            current_authorship.checkpoint(runtime, evidence=evidence)
            assert store.refresh_saved_quality(runtime)
            saved = store.read_current_quality(runtime)
            report = saved["analysis"]["selection"]
            article = next(
                row for row in report["articles"] if row["page_id"] == 1
            )
            editors = article["authorship_editors"]
            assert [row["editor"] for row in editors] == ["1"]
            summary = article["authorship_summary"]
            assert summary["other"]["editors"] == 0
            assert summary["other"]["bytes"] == 3000
            assert summary["total"]["editors"] == 1
            assert summary["total"]["bytes"] == 10000
            assert [row["name"] for row in report["authors"]] == ["Alice"]
            assert owner not in json.dumps(saved)
            output = render_quality_analysis(
                saved, None, None, "en", _NOW, resources={}
            )
            assert '<th scope="row">Hidden contributions</th>' in output

    @staticmethod
    def test_default_presets_keep_early_and_unknown_creation_years() -> None:
        """Include earlier creations and pages with unknown years."""
        articles = _articles().with_columns(
            pl
            .when(pl.col("page_id") == 1)
            .then(pl.lit(dt.date(2008, 12, 31)))
            .when(pl.col("page_id") == 3)
            .then(pl.lit(dt.date(2009, 1, 1)))
            .when(pl.col("page_id") == 4)
            .then(None)
            .otherwise(pl.col("listed_date"))
            .alias("listed_date"),
            pl.Series(
                "creation_year",
                [2007, 2008, 2009, None],
                dtype=pl.Int32,
            ),
        )
        selected = store.prepare_current_quality(
            articles,
            _evidence(),
            _activity(),
            observed_at=_NOW,
        )
        assert {row["page_id"] for row in selected["articles"]} == {
            1,
            2,
            3,
            4,
        }
        assert {
            row["page_id"] for row in selected["defaults"][0]["articles"]
        } == {
            1,
            3,
            4,
        }
        assert {
            row["page_id"] for row in selected["defaults"][1]["articles"]
        } == {
            1,
            2,
            3,
            4,
        }
        assert selected["first_year"] == 2007
        assert selected["defaults"][1]["coverage"][0]["created"] == 3
        assert {cell["year"] for cell in selected["cells"]} == {
            2007,
            2008,
            2009,
            None,
        }

    @staticmethod
    def test_default_and_all_grade_presets_are_precomputed() -> None:
        """Prepare C and unknown dates in the complete-grade preset."""
        extra = (
            _articles()
            .head(1)
            .with_columns(
                pl.lit(5, dtype=pl.Int64).alias("page_id"),
                pl.lit("C").alias("grade"),
                pl.lit(None, dtype=pl.Date).alias("listed_date"),
            )
        )
        tables = store.prepare_current_quality(
            pl.concat([_articles(), extra]),
            _evidence(),
            _activity(),
            observed_at=_NOW,
        )
        defaults = tables["defaults"]
        assert [row["coverage"][0]["total"] for row in defaults] == [3, 5]
        assert {row["grade"] for row in defaults[1]["articles"]} == {
            "FA",
            "FL",
            "GA",
            "B",
            "C",
        }
        assert defaults[1]["coverage"][0]["dated"] == 4
        store._validate(tables)
        assert all(
            set(article) == set(store.ARTICLE_SCHEMA)
            for article in tables["articles"]
        )

    @staticmethod
    def test_saved_groups_match_dynamic_density_and_reuse_samples() -> None:
        """Reuse unchanged curves while replacing changed histograms."""
        articles = _articles().with_columns(
            pl.col("grade").replace({"FL": "GA"})
        )
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=articles, updates=articles, observed_at=_NOW
            )
            assert store.refresh_saved_quality(runtime)
            result = store.read_current_quality(runtime)["analysis"]
            cells = result["selection"]["cells"]
            assert all("density" not in cell for cell in cells)
            groups = result["length_groups"]
            assert groups == quality_selection.violin_groups(
                [
                    row
                    for row in cells
                    if row["grade"] in quality_analysis.QUALITY_GRADES
                ],
                first_year=_NOW.year,
                last_year=_NOW.year,
            )
            ga = groups["grade"]["GA"]
            assert ga["minimum"] == 0
            assert ga["maximum"] == 100
            assert len(ga["density"]) == 100
            assert "FA" not in groups["grade"]
            assert groups["importance"]["Top"]["density"] == []
            path = runtime / "cache/zhwiki-article-density.json"
            identity = path.stat().st_mtime_ns
            later = _NOW + dt.timedelta(minutes=15)
            updated = articles.with_columns(pl.lit(later).alias("observed_at"))
            quality_analysis.checkpoint(
                runtime, members=updated, observed_at=later
            )
            with patch.object(
                quality_selection,
                "_violin_density",
                side_effect=AssertionError,
            ):
                assert store.refresh_saved_quality(runtime)
            assert path.stat().st_mtime_ns == identity
            current = store.read_current_quality(runtime)["analysis"]
            assert current["observed_at"] == later.isoformat()
            assert current["length_groups"] == groups
            changed = updated.with_columns(
                pl
                .when(pl.col("page_id") == 1)
                .then(125)
                .otherwise(pl.col("prose_characters"))
                .alias("prose_characters"),
                (pl.col("article_revision_id") + 1).alias(
                    "article_revision_id"
                ),
            )
            quality_analysis.checkpoint(
                runtime,
                members=changed,
                updates=changed,
                observed_at=later,
            )
            with patch.object(
                quality_selection,
                "_violin_density",
                wraps=quality_selection._violin_density,
            ) as sample:
                assert store.refresh_saved_quality(runtime)
            assert sample.call_count == 2
            fresh = store.read_current_quality(runtime)["analysis"]
            assert fresh["length_groups"]["grade"]["GA"]["maximum"] == 125
            path.write_bytes(b"invalid")
            assert store.refresh_saved_quality(runtime)
            repaired = store.read_current_quality(runtime)["analysis"]
            assert repaired["length_groups"] == fresh["length_groups"]
            assert path.read_bytes() != b"invalid"

    @staticmethod
    def test_source_comparison_matches_both_replica_clocks() -> None:
        """Discard a comparison belonging to a different projection."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=_articles(), observed_at=_NOW
            )
            assert store.refresh_saved_quality(runtime)
            comparison = {
                "available": True,
                "rows": [],
                "category_observed_at": _NOW.isoformat(),
                "pageassessments_observed_at": _NOW.isoformat(),
            }
            with patch.object(
                store.assessment_comparison, "read", return_value=comparison
            ):
                saved = store.read_current_quality(runtime)["analysis"]
                assert saved["assessment_comparison"] == comparison
                comparison["category_observed_at"] = _CUTOFF.isoformat()
                stale = store.read_current_quality(runtime)["analysis"]
                assert not stale["assessment_comparison"]["available"]

    @staticmethod
    def test_presets_share_catalog_and_use_current_grades() -> None:
        """Count pages using their current badges and heads."""
        tables = store.prepare_current_quality(
            _articles().with_columns(
                pl.lit(2007, dtype=pl.Int32).alias("creation_year"),
            ),
            _evidence(),
            _activity(),
            observed_at=_NOW,
        )
        store._validate(tables)
        for all_grades, expected_total, alice_credit in (
            (False, 3, 2),
            (True, 4, 3),
        ):
            selected = _selected_tables(tables, all_grades=all_grades)
            assert selected["coverage"]["total"].item() == expected_total
            assert selected["grade_totals"]["pages"].sum() == expected_total
            assert (
                selected["importance_totals"]["pages"].sum() == expected_total
            )
            assert selected["years"]["pages"].sum() == expected_total
            assert (
                selected["authors"]
                .filter(pl.col("name") == "Alice")["credit"]
                .item()
                == alice_credit
            )
            assert (
                selected["authors"]
                .filter(
                    pl.col("name") == "Bob",
                )
                .is_empty()
            )
            game = (
                selected["articles"]
                .filter(pl.col("page_id") == 1)
                .row(0, named=True)
            )
            assert game["grade"] == "GA"
            assert game["authorship_editors"][0]["name"] == "Alice"
            assert [
                editor["name"] for editor in game["authorship_editors"]
            ] == ["Alice", "Bob", None]
            assert game["authorship_start_revision"] == 11
            assert game["authorship_end_revision"] == 101

    @staticmethod
    def test_continuous_years_zero_measurements_and_cohort_length_groups() -> (
        None
    ):
        """Distinguish empty years, zero prose and missing prose."""
        tables = store.prepare_current_quality(
            _articles().with_columns(
                pl.lit(2007, dtype=pl.Int32).alias("creation_year"),
            ),
            _evidence(),
            _activity(),
            observed_at=_NOW,
        )
        selected = _selected_tables(tables)
        years = selected["years"]
        assert years["year"].to_list() == list(range(2007, 2027))
        assert years.filter(pl.col("year").is_in([2010, 2011]))[
            "pages"
        ].to_list() == [0, 0]
        coverage = selected["coverage"].row(0, named=True)
        assert coverage["measured"] == 2
        assert coverage["median_characters"] == 50
        lengths = selected["lengths"].filter(pl.col("group") == "grade")
        assert lengths["pages"].sum() == 3
        assert (
            lengths.filter(pl.col("grade") == "FL")["median_characters"].item()
            == 0
        )
        assert (
            lengths.filter(pl.col("grade") == "FA")["median_characters"].item()
            is None
        )

    @staticmethod
    def test_current_credit_uses_article_head_regardless_of_rating() -> None:
        """Reuse exact heads and exclude older or cross-page proofs."""
        articles = _articles().with_columns(
            pl
            .when(pl.col("page_id") != 1)
            .then(pl.col("listed_date"))
            .alias("listed_date"),
            (pl.col("talk_revision_id") + 1).alias("talk_revision_id"),
            pl
            .when(pl.col("page_id") == 2)
            .then(pl.lit(104))
            .otherwise(pl.col("article_revision_id"))
            .alias("article_revision_id"),
        )
        tables = store.prepare_current_quality(
            articles,
            pl.concat([_evidence(), _b_tables()["evidence"]]),
            _activity(),
            observed_at=_NOW,
        )
        rows = _selected_tables(tables, all_grades=True)["articles"].filter(
            pl.col("page_id").is_in([1, 2]),
        )
        assert rows["authorship_available"].to_list() == [True, False]
        assert rows["authorship_end_revision"].to_list() == [101, None]

    @staticmethod
    def test_successful_cutoff_metadata_survives_unchanged_membership() -> (
        None
    ):
        """Reuse dated oldids without repeating fallback lookups."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            original = _articles()
            quality_analysis.checkpoint(
                runtime,
                members=original,
                observed_at=_NOW,
            )
            fresh = original.with_columns(
                pl.lit(None, dtype=pl.Int64).alias("listed_oldid"),
                pl.lit(None, dtype=pl.String).alias("listed_review_link"),
                pl.lit(_NOW + dt.timedelta(hours=1)).alias("observed_at"),
            )
            saved = quality_analysis.checkpoint(
                runtime,
                members=fresh,
                observed_at=_NOW + dt.timedelta(hours=1),
            )
            assert (
                saved.sort("page_id")["listed_oldid"].to_list()
                == original["listed_oldid"].to_list()
            )
            assert (
                saved.sort("page_id")["listed_review_link"].to_list()
                == original["listed_review_link"].to_list()
            )
            revised = fresh.with_columns(
                (pl.col("listed_date") + pl.duration(days=1)).alias(
                    "listed_date",
                ),
            )
            changed = quality_analysis.checkpoint(
                runtime,
                members=revised,
                observed_at=_NOW + dt.timedelta(hours=1),
            )
            assert changed["listed_oldid"].null_count() == changed.height

    @staticmethod
    def test_new_character_evidence_never_relabels_saved_word_counts() -> None:
        """Keep old token counts as unknown weighted characters."""
        articles = _articles().with_columns(
            pl.lit(None, dtype=pl.Int64).alias("prose_characters"),
            pl.lit(80, dtype=pl.Int64).alias("prose_words"),
            pl.lit(300, dtype=pl.Int64).alias("prose_bytes"),
            pl.lit(_NOW).alias("measured_at"),
        )
        tables = store.prepare_current_quality(
            articles,
            _evidence(),
            _activity(),
            observed_at=_NOW,
        )
        for all_grades in (False, True):
            coverage = _selected_tables(tables, all_grades=all_grades)[
                "coverage"
            ]
            assert coverage["measured"].item() == 0
            assert coverage["median_characters"].null_count() == 1

    @staticmethod
    def test_current_al_badge_receives_exact_revision_credit() -> None:
        """Match the article head for an A-class list."""
        articles = (
            _articles()
            .filter(pl.col("page_id") == 1)
            .with_columns(pl.lit("AL").alias("grade"))
        )
        tables = store.prepare_current_quality(
            articles,
            _evidence(),
            _activity(),
            observed_at=_NOW,
        )
        selected = _selected_tables(tables)
        current = selected["articles"].row(0, named=True)
        assert current["grade"] == "AL"
        assert current["authorship_editors"][0]["name"] == "Alice"
        authors = selected["authors"].row(0, named=True)
        assert authors["grades"]["AL"] == 1
        assert authors["grades"]["A"] == 0


class SavedCatalogTests(TestCase):
    """Check saved table sharing, visibility, and recovery."""

    @staticmethod
    def test_saved_reader_never_joins_groups_or_writes() -> None:
        """Read both presets from one immutable universal catalog."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            assert not store.read_current_quality(runtime)["available"]
            assert list(runtime.iterdir()) == []
            quality_analysis.checkpoint(
                runtime,
                members=_articles(),
                observed_at=_NOW,
            )
            current_authorship.checkpoint(
                runtime,
                evidence=_evidence(),
            )
            quality_authors.save_activity(
                runtime / quality_authors.ACTIVITY_PATH,
                _activity(),
            )
            assert store.refresh_saved_quality(runtime)
            before = {
                str(path): path.stat().st_mtime_ns
                for path in runtime.rglob("*")
                if path.is_file()
            }
            with (
                patch.object(pl.DataFrame, "join", side_effect=AssertionError),
                patch.object(
                    pl.DataFrame,
                    "group_by",
                    side_effect=AssertionError,
                ),
            ):
                default = store.read_current_quality(runtime)
                expanded = store.read_current_quality(runtime, all_grades=True)
            assert default["analysis"]["coverage"]["total"] == 3
            assert expanded["analysis"]["coverage"]["total"] == 4
            assert set(expanded["authorship"]) == {
                "available",
                "observed_at",
                "prepared_at",
                "authors",
                "all_grades",
            }
            assert (
                default["observed_at"]
                == expanded["observed_at"]
                == _NOW.isoformat()
            )
            saved = json.loads((runtime / store._PATH).read_text())
            assert saved["schema"] == store._SCHEMA_VERSION
            assert set(saved["selection"]) == {
                "articles",
                "authors",
                "cells",
                "defaults",
                "first_year",
                "last_year",
            }
            compact = saved["selection"]["defaults"][1]
            matrix = expanded["analysis"]["selection"]
            for name in ("authors", "articles"):
                assert name not in compact
                assert matrix["defaults"][1][name] is matrix[name]
                assert matrix[name] == saved["selection"][name]
            assert not list(
                (runtime / "data/parsed").glob("current-quality-*parquet"),
            )
            prepared = saved["prepared_at"]
            assert (
                default["prepared_at"] == expanded["prepared_at"] == prepared
            )
            assert default["analysis"]["prepared_at"] == prepared
            assert expanded["authorship"]["prepared_at"] == prepared
            assert {
                str(path): path.stat().st_mtime_ns
                for path in runtime.rglob("*")
                if path.is_file()
            } == before

    def test_shared_catalog_rejects_damaged_or_ambiguous_tables(self) -> None:
        """Read a prior catalog and reject conflicting table copies."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=_articles(), observed_at=_NOW
            )
            current_authorship.checkpoint(runtime, evidence=_evidence())
            assert store.refresh_saved_quality(runtime)
            path = runtime / store._PATH
            document = json.loads(path.read_bytes())
            expected = store.read_current_quality(runtime, all_grades=True)
            selection = document["selection"]
            complete = selection["defaults"][1]
            articles = selection.pop("articles")
            path.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, "shared quality"):
                store.read_current_quality(runtime)
            selection["articles"] = articles
            complete.update(articles=articles, authors=selection["authors"])
            path.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, "shared quality"):
                store.read_current_quality(runtime)
            document["schema"] = 2
            path.write_text(json.dumps(document))
            assert (
                store.read_current_quality(runtime, all_grades=True)
                == expected
            )
            complete["authors"] = []
            path.write_text(json.dumps(document))
            with self.assertRaisesRegex(ValueError, "shared quality"):
                store.read_current_quality(runtime)

    @staticmethod
    def test_activity_uses_only_public_current_head_contributors() -> None:
        """Read a name once and ignore credited users on older heads."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=_articles(),
                observed_at=_NOW,
            )
            assert store.author_activity_names(runtime).is_empty()
            evidence = _evidence()
            current_authorship.checkpoint(runtime, evidence=evidence)
            assert store.author_activity_names(runtime)["name"].to_list() == [
                "Alice",
            ]
            retained = current_authorship.load(runtime)["evidence"]
            assert retained.sort(current_authorship.KEY).equals(
                evidence.sort(current_authorship.KEY)
            )

    @staticmethod
    def test_restriction_invalidates_the_inflight_catalog() -> None:
        """Require fresh source verification after a restriction."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=_articles(),
                observed_at=_NOW,
            )
            assert store.refresh_saved_quality(runtime)
            identity = store.current_quality_identity(runtime)
            original = (runtime / store._PATH).read_bytes()
            with patch.object(
                store, "_validate", side_effect=lambda _: notify(runtime)
            ):
                assert not store.refresh_saved_quality(runtime)
            assert store.current_quality_identity(runtime) != identity
            assert (runtime / store._PATH).read_bytes() == original
            assert not store.read_current_quality(runtime)["available"]
            assert not list(store.read_quality_presets(runtime))
            assert store.refresh_saved_quality(runtime)
            assert store.read_current_quality(runtime)["available"]

    @staticmethod
    def test_superseded_catalog_is_unavailable_until_rebuilt() -> None:
        """Keep the old selector untouched until projection succeeds."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / store._PATH
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps({"schema": 1}),
                encoding="utf-8",
            )
            original = path.read_bytes()
            assert not store.read_current_quality(runtime)["available"]
            assert not list(store.read_quality_presets(runtime))
            assert not store.refresh_saved_quality(runtime)
            assert path.read_bytes() == original
            quality_analysis.checkpoint(
                runtime,
                members=_articles(),
                observed_at=_NOW,
            )
            assert store.refresh_saved_quality(runtime)
            assert store.read_current_quality(runtime)["available"]

    @staticmethod
    def test_adjacent_coverage_presets_keep_their_baseline_on_retry() -> None:
        """Keep the comparison when counts change within a cycle."""
        quarter = dt.timedelta(minutes=15)
        later = _NOW + quarter
        first = _articles().filter(pl.col("page_id").is_in([1, 4]))
        second = _articles().filter(pl.col("page_id") != 1)
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            current_authorship.checkpoint(runtime, evidence=_evidence())
            _publish_coverage(runtime, first, _NOW)
            assert (
                "coverage_change"
                not in store.read_current_quality(runtime)["analysis"]
            )

            _publish_coverage(runtime, second, later)
            narrow = store.read_current_quality(runtime)["analysis"]
            complete = store.read_current_quality(runtime, all_grades=True)[
                "analysis"
            ]
            assert narrow["coverage_change"] == {
                "total": 0,
                "length": -1,
                "dates": 0,
                "authorship": -1,
            }
            assert complete["coverage_change"] == {
                "total": 1,
                "length": 0,
                "dates": 1,
                "authorship": 0,
            }

            updated = second.with_columns(
                pl.col("prose_characters", "prose_bytes").fill_null(0),
                pl.col("measured_at").fill_null(later),
            )
            _publish_coverage(runtime, updated, later)
            assert store.read_current_quality(runtime)["analysis"][
                "coverage_change"
            ] == {**narrow["coverage_change"], "length": 0}
            assert store.read_current_quality(runtime, all_grades=True)[
                "analysis"
            ]["coverage_change"] == {
                **complete["coverage_change"],
                "length": 1,
            }

    def test_coverage_needs_matching_adjacent_confirmed_observations(
        self,
    ) -> None:
        """Leave change unknown across gaps or changed evidence."""
        quarter = dt.timedelta(minutes=15)
        for cause in ("gap", "missing", "visibility", "contract"):
            with self.subTest(cause=cause), TemporaryDirectory() as directory:
                runtime = Path(directory)
                first = _articles()
                _publish_coverage(runtime, first, _NOW)
                if cause == "visibility":
                    notify(runtime)
                stamp = _NOW + quarter * (2 if cause == "gap" else 1)
                next_rows = (
                    first.with_columns(
                        pl.lit("new-measurement-contract").alias(
                            "measurement_contract"
                        )
                    )
                    if cause == "contract"
                    else first
                )
                _publish_coverage(
                    runtime, next_rows, stamp, confirmed=cause != "missing"
                )
                result = store.read_current_quality(runtime)["analysis"]
                assert result["available"]
                assert "coverage_change" not in result

    @staticmethod
    def test_invalid_previous_coverage_leaves_the_catalog_available() -> None:
        """Read the old projection despite damaged optional counts."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            members = _articles()
            _publish_coverage(runtime, members, _NOW)
            _publish_coverage(
                runtime, members, _NOW + dt.timedelta(minutes=15)
            )
            path = runtime / store._PATH
            document = json.loads(path.read_text())
            document["coverage_cycles"]["previous"]["counts"][0]["length"] = (
                True
            )
            path.write_text(json.dumps(document))
            saved = store.read_current_quality(runtime)["analysis"]
            assert saved["available"]
            assert "coverage_change" not in saved

    @staticmethod
    def test_missing_date_status_uses_exact_talk_identity() -> None:
        """Keep pending, interrupted and completed checks distinct."""
        articles = pl.DataFrame(
            {
                "page_id": range(1, 10),
                "grade": [
                    "B",
                    "B",
                    "B",
                    "B",
                    "GA",
                    "FL",
                    "B",
                    "Unassessed",
                    "List",
                ],
                "talk_page_id": [11, 12, 13, 14, 15, 16, None, 18, 19],
                "talk_revision_id": [21, 22, 23, 24, 25, 26, None, 28, 29],
                "listed_date": [None] * 9,
            },
            schema_overrides={"listed_date": pl.Date},
        )
        history = pl.DataFrame(
            [
                {"page_id": 5, "talk_page_id": 15, "revision_id": 25},
                {"page_id": 6, "talk_page_id": 16, "revision_id": 19},
            ],
            schema=history_store.SCHEMA,
        )
        inference = pl.DataFrame(
            [
                {
                    "page_id": page_id,
                    "talk_page_id": page_id + 10,
                    "scanned_talk_rev_id": page_id + 20,
                    "class": raw_class,
                    "attempted_at": _NOW,
                    "banner_transition_status": status,
                    "reason": reason,
                    "banner_entry_timestamp": timestamp,
                    "expected_revision": expected_revision,
                }
                for (
                    page_id,
                    raw_class,
                    status,
                    reason,
                    timestamp,
                    expected_revision,
                ) in (
                    (2, "乙", "partial", "history_gap", None, None),
                    (3, "乙", "partial", "bounded_prefix", _NOW, None),
                    (4, "乙", "proven", "contiguous_transition", _NOW, None),
                    (8, "未评", "partial", "unknown_interval", None, 27),
                    (9, "列表", "unavailable", "automatic_list", None, 29),
                )
            ],
            schema=rating_history.INFERENCE_SCHEMA,
        )
        assert store._missing_date_statuses(articles, history, inference) == {
            "1": "pending",
            "2": "interrupted",
            "3": "in_progress",
            "4": "awaiting_update",
            "5": "no_date",
            "6": "pending",
            "7": "no_talk",
            "8": "failed",
            "9": "automatic_list",
        }
        assert (
            store._missing_date_statuses(
                articles,
                history,
                inference.filter(pl.col("page_id") != 8),
            )["8"]
            == "pending"
        )

    @staticmethod
    def test_authorship_status_requires_exact_current_revision() -> None:
        """Exclude older and unresolved attempts from retry statuses."""
        attempts = pl.DataFrame(
            [(1, 99, _NOW), (2, None, _NOW), (3, 103, _NOW)],
            schema=current_authorship.ATTEMPT_SCHEMA,
            orient="row",
        )
        assert store._authorship_lookup_statuses(_articles(), attempts) == {
            "3": "retry",
        }

    @staticmethod
    def test_prose_lookup_status_distinguishes_old_measurements() -> None:
        """Treat reported zero as a completed measurement."""
        articles = _articles().with_columns(
            pl.when(pl.col("page_id") != 1).then(pl.col("prose_characters")),
        )
        assert store._missing_length_statuses(articles) == {
            "1": "needs_measurement",
            "3": "retry",
        }

    @staticmethod
    def test_projection_normalizes_saved_scores_without_rewriting_proof() -> (
        None
    ):
        """Recalculate shares using the saved assigned bytes."""
        evidence = (
            _evidence()
            .filter(pl.col("revision_id") == 101)
            .with_columns(
                pl.lit(11_000, dtype=pl.UInt32).alias("eligible_bytes"),
                pl.col("contributors").list.eval(
                    pl.element().struct.with_fields(
                        (pl.element().struct.field("bytes") / 11_000).alias(
                            "share",
                        ),
                    ),
                ),
            )
        )
        saved = evidence.to_dicts()
        report = store.prepare_current_quality(
            _articles(),
            evidence,
            _activity(),
            observed_at=_NOW,
        )
        row = next(row for row in report["articles"] if row["page_id"] == 1)
        assert row["authorship_eligible_bytes"] == 10_000
        assert row["authorship_summary"]["total"]["bytes"] == 10_000
        assert [editor["share"] for editor in row["authorship_editors"]] == [
            0.6,
            0.3,
            0.1,
        ]
        assert evidence.to_dicts() == saved


class ReviewedBannerDateTests(TestCase):
    """Verify banner dates used in the Article List date column."""

    @staticmethod
    def test_banner_date_is_displayed_without_replacing_listings() -> None:
        """Graph creation years and preserve both saved dates."""
        articles = _articles().with_columns(
            *(
                pl.when(pl.col("page_id") == 1).then(pl.col(field))
                for field in ("listed_date", "listed_oldid")
            ),
        )
        early = dt.datetime(2010, 8, 20, 18, tzinfo=dt.UTC)
        listing = dt.datetime.combine(_DAY, dt.time(18), dt.UTC)
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime,
                members=articles,
                observed_at=_NOW,
            )
            revision_timeline.commit(
                runtime,
                pl.DataFrame(
                    [
                        {
                            "page_id": page_id,
                            "year": year,
                            "edits": 1,
                            "days": [{"day": dt.date(year, 1, 1), "edits": 1}],
                            "first_edit": dt.datetime(
                                year, 1, 1, tzinfo=dt.UTC
                            ),
                            "last_edit": dt.datetime(
                                year, 1, 1, tzinfo=dt.UTC
                            ),
                            "head": page_id + 100,
                            "maximum_id": page_id + 100,
                            "after": 0,
                        }
                        for page_id, year in ((1, 2007), (3, 2008))
                    ],
                    schema=revision_timeline.UPDATE_SCHEMA,
                ),
                checked_at=_NOW,
            )
            current_authorship.checkpoint(
                runtime,
                evidence=_evidence().filter(pl.col("page_id") == 1),
            )
            for page_id, grade, entry in (
                (1, "優良", _CUTOFF),
                (2, "乙", _CUTOFF),
                (3, "典范", early),
                (4, "特色列表", listing),
            ):
                assessment_history.commit(
                    runtime,
                    _banner_history(page_id, grade, entry),
                )
            with patch.object(
                assessment_history,
                "load",
                wraps=assessment_history.load,
            ) as load:
                assert store.refresh_saved_quality(runtime)
            assert load.call_args_list == [
                call(runtime, 1),
                call(runtime, 2),
                call(runtime, 3),
                call(runtime, 4),
            ]
            analysis = store.read_current_quality(runtime)["analysis"]
        assert analysis["coverage"]["dated"] == 3
        assert analysis["coverage"]["created"] == 2
        assert {
            row["year"]: row["pages"]
            for row in analysis["years"]
            if row["pages"]
        } == {2007: 1, 2008: 1}
        rows = analysis["articles"]
        assert {row["page_id"] for row in rows} == {1, 3, 4}
        metadata = analysis["article_metadata"]
        interface = Interface("en")
        displayed = {
            row["page_id"]: row
            for row in article_rows(analysis, interface, details=False)
        }
        assert displayed[1]["assessment_date"] == _CUTOFF.date().isoformat()
        assert displayed[1]["creation_year"] == 2007
        assert displayed[4]["creation_year"] is None
        assert displayed[1]["listed_date"] == _DAY.isoformat()
        assert displayed[1]["listed_date_source"] == "banner"
        assert displayed[1]["milestone_date"] == _DAY.isoformat()
        assert displayed[1]["milestone_date_label"] == interface.table_date(
            _DAY.isoformat(),
        )
        assert displayed[1]["review_url"] is None
        assert displayed[1]["authorship"]["available"]
        assert displayed[3]["assessment_date"] == early.date().isoformat()
        assert displayed[4]["assessment_date"] == _DAY.isoformat()
        assert displayed[4]["listed_date"] is None
        assert displayed[4]["listed_date_source"] == "banner"
        assert displayed[4]["milestone_date"] is None
        assert displayed[4]["review_url"] is None
        assert not displayed[4]["authorship"]["available"]
        catalog = catalog_article(
            next(row for row in rows if row["page_id"] == 1),
            interface,
            metadata.get("1"),
        )
        assert catalog[4] == _DAY.isoformat()
        assert catalog[12] is None
        assert catalog[15:] == [
            _CUTOFF.date().isoformat(),
            "banner",
            _DAY.isoformat(),
            interface.table_date(_DAY.isoformat()),
            str(_CUTOFF.year),
            2007,
        ]
        chosen = {"GA:Top", "FA:High", "FL:Unknown"}
        assert [
            row["page_id"]
            for row in quality_directory._cohort(analysis["selection"], chosen)
        ] == [1, 3, 4]
        assert [
            row["page_id"]
            for row in quality_directory._chart_articles(
                rows,
                {"group": "grade", "value": "GA", "year": 2007},
                {"grades": ["GA"], "importance": ["Top"]},
            )
        ] == [1]
        ordered = quality_directory._sort_articles(
            rows,
            {"data": {"article_metadata": metadata}},
            {"column": 4, "descending": False},
            interface,
        )
        assert [row["page_id"] for row in ordered] == [3, 4, 1]

    def test_banner_date_requires_exact_known_transition(self) -> None:
        """Reject stale talks, heads, and unproved transitions."""
        articles = (
            _articles()
            .filter(pl.col("page_id") == 4)
            .with_columns(
                pl.lit("AL").alias("grade"),
                pl.lit(None, dtype=pl.Date).alias("listed_date"),
            )
        )
        entry = dt.datetime.combine(_DAY, dt.time(), dt.UTC)
        history = _banner_history(4, "甲级列表", entry)
        previous, current = history.spans
        cases = {
            "wrong_page": replace(history, page_id=5),
            "wrong_talk": replace(history, talk_page_id=205),
            "stale_head": replace(history, checked_head=303),
            "future_head": replace(
                history,
                head_timestamp=history.observed_at,
            ),
            "wrong_grade": replace(
                history,
                spans=(previous, replace(current, raw_class="甲")),
            ),
            "first_visible": replace(history, spans=(current,)),
            **{
                status: replace(
                    history,
                    spans=(replace(previous, status=status), current),
                )
                for status in ("gap", "hidden", "unparseable")
            },
        }
        runtime = Path()
        for name, invalid in cases.items():
            with (
                self.subTest(name=name),
                patch.object(assessment_history, "load", return_value=invalid),
            ):
                histories = quality_details.current_assessments(
                    runtime, articles
                )
                assert not list(
                    store._reviewed_banner_dates(articles, histories),
                )
        verified = replace(
            history,
            spans=(
                replace(previous, raw_class="甲", status="listed"),
                current,
            ),
        )
        with patch.object(assessment_history, "load", return_value=verified):
            histories = quality_details.current_assessments(runtime, articles)
            assert list(
                store._reviewed_banner_dates(articles, histories),
            ) == [(4, _DAY)]
