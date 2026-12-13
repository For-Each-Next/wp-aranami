"""Exercise English rating proofs against saved observations."""

# Exact source identities distinguish the regression fixtures.
# ruff: file-ignore[magic-value-comparison,private-member-access]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from wiki_fixtures import OfflineSite

from data.articles import (
    enwiki_assessment_dates as store,
    enwiki_listing_dates as quality_dates,
)
from shared.sources.assessment_history import HistoricalRevision, HistoryBudget
from tasks.enwiki import assessment_dates as collector

_SCOPE = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
_TALK = 200
_BANNER = "{{WPVG|class=B}}"
_INHERITED = "{{WPBS|class=B|1={{WPVG}}}}"


def _members(head: int = 10) -> pl.DataFrame:
    """Construct one complete English assessment identity.

    Returns:
        Source-shaped project membership for an English article.
    """
    return pl.DataFrame({
        "page_id": [100],
        "page_namespace": [0],
        "page_is_redirect": [0],
        "talk_page_id": [_TALK],
        "talk_page_rev": [head],
        "pa_class": ["B"],
    })


def _revision(
    number: int,
    text: str | None,
) -> tuple[int, HistoricalRevision]:
    """Build a visible or unavailable revision at a stable UTC date.

    Returns:
        The talk ID and exact revision as yielded by the source adapter.
    """
    return _TALK, HistoricalRevision(
        number, number - 1, _SCOPE - dt.timedelta(days=20 - number), text
    )


def _redirects(_site: OfflineSite, template: str) -> tuple[str, ...]:
    """Supply offline aliases for both assessment templates.

    Returns:
        The fixture redirect corresponding to the requested template.
    """
    return (
        ("Template:WPBS",)
        if template.endswith("banner shell")
        else ("Template:WPVG",)
    )


class EnglishAssessmentDatesTests(TestCase):
    """Validate complete, resumable and hidden rating histories."""

    @staticmethod
    def test_resume_exact_parent_and_reuse_completed_proof() -> None:
        """A newer unchanged head can connect to an existing date."""
        first = [_revision(10, _INHERITED), _revision(9, _BANNER)]
        second = [_revision(8, "{{WPVG|class=C}}")]
        third = [_revision(11, _BANNER)]
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector, "template_aliases", side_effect=_redirects
            ),
            patch.object(
                collector,
                "read_talk_revision_batches",
                side_effect=[(first,), (second,), (third,)],
            ) as read_source,
        ):
            runtime = Path(directory)
            site = OfflineSite("en", "wikipedia")
            collector.refresh(
                site, _members(), _SCOPE, runtime, should_yield=lambda: False
            )
            row = store.read(runtime).row(0, named=True)
            assert row["assessment_date"] is None
            assert row["date_status"] == "in_progress"
            assert (
                store.read_progress(runtime)["expected_revision"].item() == 8
            )

            collector.refresh(
                site, _members(), _SCOPE, runtime, should_yield=lambda: False
            )
            assert read_source.call_args.args[1] == {_TALK: 8}
            row = store.read(runtime).row(0, named=True)
            expected = (_SCOPE - dt.timedelta(days=11)).date()
            assert row["assessment_date"] == expected
            assert row["date_status"] == "proven"

            collector.refresh(
                site, _members(11), _SCOPE, runtime, should_yield=lambda: False
            )
            assert read_source.call_args.kwargs["stops"] == {_TALK: 10}
            after = store.read(runtime).row(0, named=True)
            assert after["talk_page_rev"] == 11
            assert after["assessment_date"] == expected

    @staticmethod
    def test_keep_an_admitted_batch_after_the_source_deadline() -> None:
        """Commit evidence from the last permitted read."""

        def read(
            *_args: object, budget: HistoryBudget, **_options: object
        ) -> tuple[list[tuple[int, HistoricalRevision]], ...]:
            """Let the deadline expire during the last read.

            Returns:
                The verified talk revisions from that batch.
            """
            budget.deadline = 0
            return ([_revision(10, _BANNER), _revision(9, "")],)

        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector, "template_aliases", side_effect=_redirects
            ),
            patch.object(collector, "read_talk_revision_batches", read),
        ):
            runtime = Path(directory)
            collector.refresh(
                OfflineSite("en", "wikipedia"),
                _members(),
                _SCOPE,
                runtime,
                should_yield=lambda: False,
            )
            row = store.read(runtime).row(0, named=True)
        assert row["date_status"] == "proven"
        expected = (_SCOPE - dt.timedelta(days=10)).date()
        assert row["assessment_date"] == expected

    @staticmethod
    def test_hidden_revision_cannot_prove_a_boundary() -> None:
        """A visible grade after a hidden predecessor stays undated."""
        batch = [
            _revision(10, _BANNER),
            _revision(9, None),
            _revision(8, "{{WPVG|class=C}}"),
        ]
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector, "template_aliases", side_effect=_redirects
            ),
            patch.object(
                collector, "read_talk_revision_batches", return_value=(batch,)
            ),
        ):
            runtime = Path(directory)
            collector.refresh(
                OfflineSite("en", "wikipedia"),
                _members(),
                _SCOPE,
                runtime,
                should_yield=lambda: False,
            )
            row = store.read(runtime).row(0, named=True)
        assert row["assessment_date"] is None
        assert row["date_status"] == "failed"
        assert row["date_failure_revision"] == 9

    @staticmethod
    def test_saved_promotion_remains_separate_from_assessment() -> None:
        """An independent promotion supplies its own milestone."""
        milestone = dt.date(2010, 5, 1)
        cache = pl.DataFrame(
            [(100, "FA", _TALK, 5, "fixture", milestone)],
            schema=quality_dates.SCHEMA,
            orient="row",
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(quality_dates, "load", return_value=cache) as load,
        ):
            runtime = Path(directory)
            row = store.read(runtime).row(0, named=True)
            load.assert_called_once_with(runtime=runtime)
        assert row["talk_page_rev"] == 5
        assert row["assessment_date"] is None
        assert row["milestone_date"] == milestone
        assert row["date_status"] == "pending"

    @staticmethod
    def test_conflicting_assessments_and_quoted_examples_stay_unknown() -> (
        None
    ):
        """Use only supported active template evidence."""
        site = OfflineSite("en", "wikipedia")
        with patch.object(
            collector, "template_aliases", side_effect=_redirects
        ):
            aliases = collector._aliases(site, collector.HistoryBudget())
        assert aliases is not None
        assert aliases.grade(_INHERITED) == "B"
        assert aliases.grade("<!-- {{WPVG|class=C}} -->") == "not-listed"
        assert aliases.grade("{{WPBS|class=B|1={{WPVG|class=C}}}}") is None
        assert aliases.grade("{{WPVG|class={{example}}}}") is None
        assert aliases.grade("{{WPVG}}") is not None
        assert not aliases.grade("{{WPVG}}")

    def test_history_repair_reuses_only_public_banner_facts(self) -> None:
        """Reuse unchanged grades after a checkpoint is withdrawn."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        site = OfflineSite("en", "wikipedia")
        batch = [_revision(10, _INHERITED), _revision(9, "{{WPVG|class=C}}")]
        self.enterContext(
            patch.object(collector, "template_aliases", side_effect=_redirects)
        )
        reads = self.enterContext(
            patch.object(
                collector, "read_talk_revision_batches", return_value=(batch,)
            )
        )
        collector.refresh(
            site, _members(), _SCOPE, runtime, should_yield=lambda: False
        )
        with patch.object(
            collector._Banners, "grade", side_effect=AssertionError
        ):
            collector.refresh(
                site, _members(), _SCOPE, runtime, should_yield=lambda: False
            )
            reads.assert_called_once()
            store.invalidate(runtime, {11: _TALK})
            assert store.read(runtime).height == 1
            store.invalidate(runtime, {9: _TALK})
            assert store.read(runtime).is_empty()
            collector.refresh(
                site, _members(), _SCOPE, runtime, should_yield=lambda: False
            )
            assert store.read(runtime).height == 1
        assert reads.call_count == 2
        versions = pl.DataFrame({
            "talk_page_id": [_TALK],
            "visibility_version": ["changed"],
        })
        with patch.object(
            store.RevisionStore,
            "talk_visibility_versions",
            return_value=versions,
        ):
            assert store.read_progress(runtime).is_empty()
