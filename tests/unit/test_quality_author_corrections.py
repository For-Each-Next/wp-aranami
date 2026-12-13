"""Verify saved proofs reach author counts and activity readers."""

# Retain explicit contributor thresholds and unittest exception style.
# ruff: file-ignore[private-member-access]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import (
    authorship_corrections as proofs,
    authorship_store,
    current_assessments,
    current_authorship,
    milestone_store,
    quality_analysis,
    quality_authors,
)
from data.articles.storage import AUTHORSHIP_PATH, MILESTONES_PATH
from shared.sources.quarry import users
from tasks.articles import quality_authors as activity_collector

_NOW = dt.datetime(2026, 11, 10, 16, tzinfo=dt.UTC)
_DAY = dt.date(2026, 1, 1)


def _contributors() -> list[dict]:
    """Provide one inflated leader and an exact 33% contributor.

    Returns:
        Valid raw byte/token shares for both source contracts.
    """
    return [
        {
            "editor": "1",
            "name": "Cleanup",
            "tokens": 1,
            "bytes": 67,
            "share": 0.67,
        },
        {
            "editor": "2",
            "name": "Exact",
            "tokens": 1,
            "bytes": 33,
            "share": 0.33,
        },
    ]


def _proof_record(
    page_id: int,
    revision: int,
    contract: str,
    *,
    fetched_at: dt.datetime = _NOW,
) -> pl.DataFrame:
    """Prove forty unchanged bytes belonged to a registered predecessor.

    Returns:
        One complete proof bound to the supplied raw observation.
    """
    proof = {
        "proof_contract": proofs.PROOF_CONTRACT,
        "origin_revision": revision - 50,
        "parent_revision": revision - 51,
        "before_source_sha256": "a" * 64,
        "after_source_sha256": "b" * 64,
        "before_tokens_sha256": "c" * 64,
        "after_tokens_sha256": "d" * 64,
        "before_characters": 99,
        "after_characters": 100,
        "matched_characters": 99,
        "added_characters": 1,
        "removed_reference_bytes": 1000,
    }
    proof = {"proof_id": proofs.proof_digest(proof), **proof}
    return pl.DataFrame(
        [
            {
                "page_id": page_id,
                "revision_id": revision,
                "raw_contract": contract,
                "raw_fetched_at": fetched_at,
                "eligible_bytes": 100,
                "observed_at": _NOW + dt.timedelta(minutes=10),
                "status": "complete",
                "checked_origins": [proof["origin_revision"]],
                "proofs": [proof],
                "transfers": [
                    {
                        "proof_id": proof["proof_id"],
                        "token_id": f"{page_id}:1",
                        "token_start": 0,
                        "token_stop": 40,
                        "raw_editor": "1",
                        "editor": "3",
                        "name": "Original",
                        "origin": revision - 100,
                        "bytes": 40,
                        "characters": 40,
                    },
                ],
            },
        ],
        schema=proofs.SCHEMA,
    )


class SavedQualityAuthorCorrectionTests(TestCase):
    """Read corrected credits without rewriting raw facts."""

    @override
    def setUp(self) -> None:
        """Save source artifacts before applying proofs."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        raw = pl.DataFrame(
            [
                {
                    "page_id": 1,
                    "date": _DAY,
                    "grade": "GA",
                    "action": "added",
                    "contract": authorship_store.CONTRACT,
                    "eligible_bytes": 100,
                    "listing_revision": 200,
                    "creation_revision": 10,
                    "cutoff": dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
                    "creation": dt.datetime(2020, 1, 1, tzinfo=dt.UTC),
                    "fetched_at": _NOW,
                    "authors": ["Cleanup"],
                    "contributors": _contributors(),
                },
            ],
            schema=authorship_store.SCHEMA,
        )
        authorship_store.save(self.runtime / AUTHORSHIP_PATH, raw)
        milestone_store.sync_events(
            pl.DataFrame([
                {
                    "page_id": 1,
                    "title": "Quality game",
                    "talk_page_id": 101,
                    "revision_id": 901,
                    "date": _DAY,
                    "kind": "quality",
                    "grade": "GA",
                    "action": "added",
                    "parameter": "action1",
                },
            ]),
            self.runtime / MILESTONES_PATH,
        )
        membership = pl.DataFrame([
            {
                "page_id": 1,
                "page_title": "Quality game",
                "page_revision": 200,
                "page_namespace": 0,
                "page_is_redirect": 0,
                "pa_class": "优良",
            },
            {
                "page_id": 2,
                "page_title": "Current B list",
                "page_revision": 300,
                "page_namespace": 0,
                "page_is_redirect": 0,
                "pa_class": "乙级列表",
            },
        ])
        current_assessments.save(
            self.runtime / current_assessments.DEFAULT_PATH,
            membership,
            observed_at=_NOW,
        )
        current_authorship.checkpoint(
            self.runtime,
            members=current_authorship.prepare_membership(
                membership,
                _NOW,
            ).with_columns(
                pl.lit("fixture").alias("banner_contract"),
                pl.lit(300, dtype=pl.Int64).alias("revision_id"),
                pl.lit(102, dtype=pl.Int64).alias("talk_page_id"),
                pl.lit(400, dtype=pl.Int64).alias("talk_revision"),
                pl.lit(399, dtype=pl.Int64).alias("listing_talk_revision"),
                pl.lit(_NOW).alias("listing_timestamp"),
            ),
            evidence=pl.DataFrame(
                [
                    {
                        "page_id": 2,
                        "revision_id": 300,
                        "contract": current_authorship.CONTRACT,
                        "eligible_bytes": 100,
                        "revision_timestamp": _NOW - dt.timedelta(hours=1),
                        "fetched_at": _NOW,
                        "contributors": _contributors(),
                    },
                ],
                schema=current_authorship.EVIDENCE_SCHEMA,
            ),
        )
        self.articles = pl.DataFrame(
            [
                {
                    "page_id": 1,
                    "title": "Quality game",
                    "grade": "GA",
                    "article_revision_id": 200,
                    "talk_page_id": 101,
                    "talk_revision_id": 901,
                    "listed_date": _DAY,
                },
                {
                    "page_id": 2,
                    "title": "Current B list",
                    "grade": "BL",
                    "article_revision_id": 300,
                    "talk_page_id": 102,
                    "talk_revision_id": 400,
                },
            ],
            schema=quality_analysis.ARTICLE_SCHEMA,
        )
        self.raw_files = {
            path: path.read_bytes()
            for path in (self.runtime / "data/parsed").rglob("*.parquet")
        }

    def _save_proofs(self) -> None:
        """Retain synthetic exact-source corrections."""
        rows = [
            _proof_record(1, 200, authorship_store.CONTRACT),
            _proof_record(2, 300, current_authorship.CONTRACT),
        ]
        proofs.merge_save(self.runtime / proofs.DEFAULT_PATH, pl.concat(rows))

    def _assert_raw_files_unchanged(self) -> None:
        """Keep every initial source file unchanged."""
        assert all(
            path.read_bytes() == original
            for path, original in self.raw_files.items()
        )

    def test_activity_uses_the_same_corrected_hq_and_b_names(self) -> None:
        """Refresh activity for corrected names once per pass."""
        self._save_proofs()
        observed = pl.DataFrame(
            [
                {"name": name, "last_active": _NOW - dt.timedelta(hours=1)}
                for name in ("Original",)
            ],
            schema=users.SCHEMA,
        )
        with (
            patch.object(
                quality_analysis,
                "load_articles",
                return_value=self.articles,
            ),
            patch.object(
                activity_collector,
                "fetch_user_activity",
                return_value=observed,
            ) as fetch,
            patch.object(
                proofs,
                "load",
                wraps=proofs.load,
            ) as load,
        ):
            activity_collector.refresh_quality_author_activity(
                Mock(),
                runtime=self.runtime,
            )
        assert set(fetch.call_args.args[1]) == {"Original"}
        load.assert_called_once_with(self.runtime / proofs.DEFAULT_PATH)
        saved = quality_authors.load_activity(
            self.runtime / quality_authors.ACTIVITY_PATH,
        )
        assert set(saved["name"]) == {"Original"}
        self._assert_raw_files_unchanged()

    def test_unavailable_current_evidence_does_not_use_listed_authors(
        self,
    ) -> None:
        """Leave activity unobserved without current evidence."""
        self._save_proofs()
        with (
            patch.object(
                quality_analysis,
                "load_articles",
                return_value=self.articles,
            ),
            patch.object(
                current_authorship,
                "load",
                side_effect=ValueError("unavailable current evidence"),
            ),
            patch.object(
                activity_collector,
                "fetch_user_activity",
            ) as fetch,
            patch.object(activity_collector._LOGGER, "warning") as warning,
        ):
            activity_collector.refresh_quality_author_activity(
                Mock(),
                runtime=self.runtime,
            )
        fetch.assert_not_called()
        assert quality_authors.load_activity(
            self.runtime / quality_authors.ACTIVITY_PATH,
        ).is_empty()
        warning.assert_called_once()
        self._assert_raw_files_unchanged()
